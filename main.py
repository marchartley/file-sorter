#!/usr/bin/env python3

import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from src import gui_duplicates, gui_sorter
from src.preview_settings import settings_from_args
from src.review_output import DEFAULT_OUTPUT, OutputPicker, validate_source


class App:
    def __init__(self, root, settings, source=None):
        self.root = root
        self.folder = None
        self.output = None
        self.scan_pending = False
        self.scan_job = None
        self.quarantining = False
        self.sorter_needs_refresh = False
        root.title('File Sorter and Duplicate Finder')
        root.geometry('1200x820')
        root.minsize(850, 560)

        toolbar = ttk.Frame(root, padding=10)
        toolbar.pack(fill='x')
        self.open_btn = ttk.Button(
            toolbar, text='Open folder...', command=self.open_folder
        )
        self.open_btn.pack(side='left')
        self.folder_text = tk.StringVar(master=root, value='Choose a folder to begin.')
        ttk.Label(toolbar, textvariable=self.folder_text).pack(side='left', padx=8)
        self.output_picker = OutputPicker(root, self.set_output)
        self.output_picker.pack(fill='x')

        banner = ttk.Frame(root, padding=(10, 0, 10, 8))
        banner.pack(fill='x')
        self.review_btn = ttk.Button(
            banner,
            text='Review duplicates',
            command=self.view_duplicates,
            state='disabled',
        )
        self.review_btn.pack(side='right')
        self.scan_status = tk.StringVar(master=root)
        ttk.Label(banner, textvariable=self.scan_status, wraplength=680).pack(
            side='left', fill='x', expand=True
        )

        self.tabs = ttk.Notebook(root)
        self.tabs.pack(fill='both', expand=True)
        self.sorting_tab = ttk.Frame(self.tabs)
        self.duplicates_tab = ttk.Frame(self.tabs)
        self.tabs.add(self.sorting_tab, text='Sorting')
        self.tabs.add(self.duplicates_tab, text='Duplicates', state='disabled')
        self.sorter = gui_sorter.App(
            root,
            settings,
            container=self.sorting_tab,
            on_files_changed=self.queue_scan,
        )
        self.duplicates = gui_duplicates.App(
            root,
            settings,
            container=self.duplicates_tab,
            on_update=self.duplicate_update,
        )
        self.tabs.bind('<<NotebookTabChanged>>', self.tab_changed)
        root.protocol('WM_DELETE_WINDOW', self.close)
        if source is None:
            root.after_idle(self.open_folder)
        else:
            root.after_idle(self.load_folder, source)

    def open_folder(self):
        if self.quarantining:
            return
        selected = filedialog.askdirectory(parent=self.root, mustexist=True)
        if not selected:
            return
        try:
            folder = validate_source(selected)
        except (OSError, ValueError, RuntimeError) as error:
            messagebox.showerror('Invalid source folder', str(error), parent=self.root)
            return
        self.load_folder(folder)

    def load_folder(self, folder):
        if self.folder != folder:
            self.output = folder / DEFAULT_OUTPUT
        self.folder = folder
        self.folder_text.set(str(folder))
        self.output_picker.show_path(folder, self.output)
        self.sorter_needs_refresh = False
        self.duplicates.history.clear()
        self.tabs.tab(self.duplicates_tab, state='normal')
        self.tabs.select(self.sorting_tab)
        self.queue_scan()
        self.sorter.load_folder(folder, self.output)

    def set_output(self, output):
        if self.quarantining:
            return
        self.output = output
        self.output_picker.show_path(self.folder, output)
        self.queue_scan()
        self.sorter.set_output(output)

    def queue_scan(self):
        """Discard results superseded by a folder change or a sorter move."""
        self.scan_pending = True
        if self.duplicates.operation == 'scan_done':
            self.duplicates.cancel.set()
        if self.duplicates.groups or self.duplicates.errors:
            self.duplicates.groups = []
            self.duplicates.errors = []
            self.duplicates.show()
        self.scan_status.set('Preparing duplicate scan...')
        self.review_btn.configure(state='disabled')
        if self.scan_job is not None:
            self.root.after_cancel(self.scan_job)
        self.scan_job = self.root.after(300, self.start_pending_scan)

    def start_pending_scan(self):
        self.scan_job = None
        if self.scan_pending and not self.duplicates.busy:
            self.scan_pending = False
            self.duplicates.scan_folder(self.folder, output=self.output)

    def duplicate_update(self, event, result):
        if event == 'started':
            self.review_btn.configure(state='disabled')
            if result == 'scan_done':
                self.scan_status.set('Scanning for duplicates in the background...')
            else:
                self.quarantining = True
                self.sorter.set_review_enabled(False)
                self.open_btn.configure(state='disabled')
                self.output_picker.button.configure(state='disabled')
                self.scan_status.set('Moving duplicates to quarantine...')
            return

        if self.quarantining:
            self.quarantining = False
            self.sorter.set_review_enabled(True)
            self.open_btn.configure(state='normal')
            self.output_picker.button.configure(state='normal')
            self.sorter_needs_refresh = True
            if self.sorting_is_visible():
                self.show_sorter()

        if self.scan_pending:
            if self.scan_job is None:
                self.start_pending_scan()
            return
        if event == 'undo_done':
            self.sorter_needs_refresh = True
            self.queue_scan()
        elif event in {'scan_done', 'delete_done'}:
            groups = self.duplicates.groups
            copies = sum(len(group) - 1 for group in groups)
            if groups:
                copy_label = 'copy' if copies == 1 else 'copies'
                group_label = 'group' if len(groups) == 1 else 'groups'
                self.scan_status.set(
                    f'{copies:,} duplicate {copy_label} in {len(groups):,} {group_label}.'
                )
            else:
                self.scan_status.set('No duplicate copies to review.')
            self.review_btn.configure(
                text='Review duplicates', command=self.view_duplicates, state='normal'
            )
        elif event in {'cancelled', 'error'}:
            self.scan_status.set(
                'Duplicate scan cancelled.'
                if event == 'cancelled'
                else f'Duplicate operation failed. {result}'
            )
            self.review_btn.configure(
                text='Scan duplicates', command=self.retry_scan, state='normal'
            )

    def retry_scan(self):
        self.queue_scan()
        self.view_duplicates()

    def view_duplicates(self):
        self.tabs.select(self.duplicates_tab)

    def sorting_is_visible(self):
        return self.tabs.select() == str(self.sorting_tab)

    def tab_changed(self, event):
        if self.sorting_is_visible():
            self.duplicates.preview.clear()
            self.show_sorter()
        else:
            self.sorter.preview.clear()
            self.duplicates.show_preview()

    def show_sorter(self):
        if self.quarantining:
            self.sorter.status.set('Waiting for duplicate moves to finish...')
        elif self.sorter_needs_refresh:
            self.sorter_needs_refresh = False
            self.sorter.refresh_files()
        self.sorter.show()
        # elif self.folder is not None:
        #     self.sorter.show()

    def close(self):
        if self.quarantining:
            messagebox.showinfo(
                'Quarantine in progress',
                'Wait for duplicate moves to finish before closing.',
                parent=self.root,
            )
            return
        if (
            not self.sorter.preview.can_close()
            or not self.duplicates.preview.can_close()
        ):
            return
        self.duplicates.cancel.set()
        self.sorter.cancel_scan()
        self.sorter.preview.clear()
        self.duplicates.preview.clear()
        self.sorter.stop_spinner()
        self.root.destroy()


if __name__ == '__main__':
    settings, source = settings_from_args(
        'Sort files and review duplicates in one window.', with_source=True
    )
    if source is not None:
        try:
            source = validate_source(source)
        except (OSError, ValueError, RuntimeError) as error:
            raise SystemExit(f'Invalid source folder: {error}') from None
    root = tk.Tk()
    App(root, settings, source)
    root.mainloop()
