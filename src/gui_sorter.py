#!/usr/bin/env python3

import queue
import shutil
import threading
from functools import wraps
from pathlib import Path
import tkinter as tk
from tkinter import ttk, filedialog, messagebox, simpledialog

from src.file_paths import rename_without_overwriting, unique_path, walk_files
from src.file_preview import PreviewPane
from src.preview_settings import extension, load_preview_settings, settings_from_args
from src.review_output import (
    DEFAULT_OUTPUT,
    LINK_CATEGORIES,
    OutputPicker,
    is_output_directory,
    link_file,
    prepare_category,
    reviewed_files,
    validate_source,
)


def busy_operation(label):
    """Show activity for synchronous operations; nested calls share the indicator."""

    def decorate(fn):
        @wraps(fn)
        def wrapped(self, *args, **kwargs):
            outer = self.busy_depth == 0
            self.busy_depth += 1
            if outer:
                self.start_spinner(label)
                self.root.update_idletasks()
            try:
                return fn(self, *args, **kwargs)
            finally:
                self.busy_depth -= 1
                if outer:
                    if self.scan_cancel is not None:
                        self.start_spinner('Scanning folder...')
                    elif self.preview.loading:
                        self.start_spinner('Loading preview...')
                    else:
                        self.stop_spinner()

        return wrapped

    return decorate


class App:
    def __init__(
        self,
        root,
        settings=None,
        *,
        container=None,
        on_files_changed=None,
    ):
        self.root = root
        self.container = root if container is None else container
        self.on_files_changed = on_files_changed
        self.review_enabled = True
        self.preview_settings = (
            settings if settings is not None else load_preview_settings()
        )
        if container is None:
            root.title('File Sorter')
            root.geometry('1100x780')
            root.minsize(700, 480)
        self.busy_depth = 0
        self.spinner_job = None
        self.spinner_angle = 0
        self.folder = None
        self.output = None
        self.all_files = []
        self.files = []
        self.index = 0
        self.history = []
        self.scan_cancel = None
        self.scan_poll = None
        self.status = tk.StringVar(
            value='Open a folder to begin. Files will be moved, not erased.'
        )
        self.info = tk.StringVar()
        top = ttk.Frame(self.container, padding=8)
        top.pack(fill='x')
        self.spinner = tk.Canvas(
            top,
            width=22,
            height=22,
            highlightthickness=0,
            background=ttk.Style(root).lookup('TFrame', 'background')
            or root.cget('background'),
        )
        self.spinner.pack(side='left', padx=(0, 6))
        self.activity = tk.StringVar(value='')
        ttk.Label(top, textvariable=self.activity).pack(side='left', padx=(0, 8))
        if container is None:
            ttk.Button(top, text='Open folder...', command=self.open_folder).pack(
                side='left'
            )
            self.output_picker = OutputPicker(self.container, self.set_output)
            self.output_picker.pack(fill='x')
        else:
            self.output_picker = None
        self.recursive = tk.BooleanVar(value=True)
        recursive = ttk.Checkbutton(
            top,
            text='Include subfolders',
            variable=self.recursive,
            command=self.refresh_files if container is not None else None,
        )
        recursive.pack(side='left', padx=12)
        ttk.Label(top, text='Category').pack(side='left')
        self.category = ttk.Combobox(
            top,
            values=(
                'All categories',
                *self.preview_settings.group_names,
                'Ungrouped files',
            ),
            state='readonly',
            width=24,
        )
        self.category.current(0)
        self.category.pack(side='left', padx=6)
        self.category.bind('<<ComboboxSelected>>', self.select_category)
        self.review_controls = [recursive]
        ttk.Label(top, textvariable=self.info).pack(side='right')
        ttk.Label(
            self.container, textvariable=self.status, padding=8, wraplength=1000
        ).pack(fill='x')
        self.preview = PreviewPane(
            self.container,
            settings=self.preview_settings,
            on_loading_changed=self.preview_loading_changed,
        )
        self.preview.frame.pack(fill='both', expand=True)
        controls = ttk.Frame(self.container, padding=10)
        controls.pack(fill='x')
        for label, command in [
            ('Previous', lambda: self.navigate(-1)),
            ('Next / skip', lambda: self.navigate(1)),
            ('Undo (Ctrl+Z)', self.undo),
            ('Keep (K)', lambda: self.mark('Kept')),
            ('Keep as... (R)', lambda: self.mark('Kept', rename=True)),
            ('Deleted (D)', lambda: self.mark('Deleted')),
            ('Uncertain (U)', lambda: self.mark('Uncertain')),
        ]:
            button = ttk.Button(controls, text=label, command=command)
            button.pack(side='left', expand=True, fill='x', padx=3)
            self.review_controls.append(button)
        for key, fn in [
            ('k', lambda: self.mark('Kept')),
            ('r', lambda: self.mark('Kept', rename=True)),
            ('d', lambda: self.mark('Deleted')),
            ('u', lambda: self.mark('Uncertain')),
            ('Left', lambda: self.preview.change_page(-1)),
            ('Right', lambda: self.preview.change_page(1)),
            ('Control-z', self.undo),
        ]:
            root.bind(
                '<' + key + '>',
                lambda event, f=fn: (
                    f()
                    if event.widget.winfo_toplevel() == root
                    and self.container.winfo_ismapped()
                    and self.review_enabled
                    and self.scan_cancel is None
                    and not isinstance(
                        event.widget,
                        (tk.Entry, ttk.Entry, ttk.Combobox, tk.Text, ttk.Treeview),
                    )
                    else None
                ),
            )
        if container is None:
            root.protocol('WM_DELETE_WINDOW', self.close)
        self.preview.clear()

    def start_spinner(self, label):
        self.activity.set(label)
        if self.spinner_job is None:
            self.spin()

    def spin(self):
        self.spinner.delete('all')
        self.spinner.create_oval(3, 3, 19, 19, outline='#bbbbbb', width=2)
        self.spinner.create_arc(
            3,
            3,
            19,
            19,
            start=self.spinner_angle,
            extent=110,
            style='arc',
            outline='#2878bd',
            width=3,
        )
        self.spinner_angle = (self.spinner_angle - 30) % 360
        self.spinner_job = self.root.after(65, self.spin)

    def stop_spinner(self):
        if self.spinner_job is not None:
            self.root.after_cancel(self.spinner_job)
            self.spinner_job = None
        self.spinner.delete('all')
        self.activity.set('')

    def close(self):
        if not self.preview.can_close():
            return
        self.cancel_scan()
        self.preview.clear()
        self.stop_spinner()
        self.root.destroy()

    def open_folder(self):
        name = filedialog.askdirectory()
        if not name:
            return
        try:
            folder = validate_source(name)
        except (OSError, ValueError, RuntimeError) as error:
            messagebox.showerror('Invalid source folder', str(error), parent=self.root)
            return
        self.load_folder(folder)

    def load_folder(self, folder, output=None):
        self.folder = folder
        self.all_files = []
        self.files = []
        self.index = 0
        self.history = []
        self.set_output(folder / DEFAULT_OUTPUT if output is None else output)

    def set_output(self, output):
        self.output = output
        if self.output_picker is not None:
            self.output_picker.show_path(self.folder, output)
        self.refresh_files()

    def set_review_enabled(self, enabled):
        self.review_enabled = enabled
        self.update_review_controls()

    def update_review_controls(self):
        enabled = self.review_enabled and self.scan_cancel is None
        for control in self.review_controls:
            control.configure(state='normal' if enabled else 'disabled')
        self.category.configure(state='readonly' if enabled else 'disabled')

    def cancel_scan(self):
        if self.scan_cancel is not None:
            self.scan_cancel.set()
            self.scan_cancel = None
        if self.scan_poll is not None:
            self.root.after_cancel(self.scan_poll)
            self.scan_poll = None

    def refresh_files(self, preferred_path=None):
        if self.folder is None:
            return
        if preferred_path is None and self.files:
            preferred_path = self.files[self.index]
        self.cancel_scan()
        self.preview.clear()
        self.scan_cancel = cancel = threading.Event()
        self.update_review_controls()
        self.info.set('')
        self.status.set(f'Scanning {self.folder}...')
        self.start_spinner('Scanning folder...')
        folder, output = self.folder, self.output
        recursive = self.recursive.get()
        settings = self.preview_settings
        result = queue.SimpleQueue()

        def check_cancel():
            if cancel.is_set():
                raise InterruptedError

        def scan():
            try:
                reviewed = reviewed_files(output)
                files = [
                    path
                    for path in walk_files(
                        folder,
                        skip_directory=lambda path: is_output_directory(path, output),
                        recursive=recursive,
                        check_cancel=check_cancel,
                    )
                    if path not in reviewed and path.is_file()
                ]
                check_cancel()
                files.sort(
                    key=lambda path: (
                        settings.group(path),
                        extension(path),
                        str(path).casefold(),
                    )
                )
                result.put((files, None))
            except Exception as error:
                if not cancel.is_set():
                    result.put(([], error))

        def poll():
            if self.scan_cancel is not cancel:
                return
            self.scan_poll = None
            try:
                files, error = result.get_nowait()
            except queue.Empty:
                self.scan_poll = self.root.after(80, poll)
                return
            self.scan_cancel = None
            self.update_review_controls()
            self.stop_spinner()
            self.all_files = files
            self.filter_files(preferred_path)
            if error is not None:
                self.status.set(f'Could not scan {folder}. {error}')

        threading.Thread(target=scan, daemon=True).start()
        self.scan_poll = self.root.after(80, poll)

    def select_category(self, event):
        self.filter_files()
        self.container.focus_set()

    def filter_files(self, preferred_path=None):
        current = preferred_path
        if current is None and self.files:
            current = self.files[self.index]
        group = self.category.current() - 1
        self.files = (
            self.all_files.copy()
            if group < 0
            else [
                path
                for path in self.all_files
                if self.preview_settings.group(path) == group
            ]
        )
        if current in self.files:
            self.index = self.files.index(current)
        else:
            self.index = min(self.index, max(0, len(self.files) - 1))
        self.show()

    def preview_loading_changed(self, loading):
        if loading:
            self.start_spinner('Loading preview...')
        elif not self.busy_depth and self.scan_cancel is None:
            self.stop_spinner()

    @busy_operation('Loading preview...')
    def show(self):
        if self.scan_cancel is not None:
            return
        preview_visible = self.container is self.root or self.container.winfo_ismapped()
        if not self.files:
            self.info.set('0 remaining')
            if self.all_files:
                status = 'No unclassified files in this category.'
            elif self.folder is not None:
                status = 'No unclassified files remain in this session.'
            else:
                status = 'Open a folder to begin.'
            self.status.set(status)
            if preview_visible:
                self.preview.show()
            return

        self.index = min(max(self.index, 0), len(self.files) - 1)
        path = self.files[self.index]
        self.info.set(f'{self.index + 1} / {len(self.files)} remaining')
        try:
            self.status.set(
                f'{path.relative_to(self.folder)}  --  {path.stat().st_size:,} bytes'
            )
        except OSError:
            self.status.set(str(path.relative_to(self.folder)))
        if preview_visible:
            self.preview.show(path)

    @busy_operation('Loading preview...')
    def navigate(self, delta):
        if self.files:
            self.index = (self.index + delta) % len(self.files)
            self.show()

    @busy_operation('Recording decision...')
    def mark(self, category, *, rename=False):
        if not self.files:
            return
        category = category.capitalize()
        p = self.files[self.index]
        name = p.name
        linked = category in LINK_CATEGORIES
        if category == 'Kept' and rename:
            name = simpledialog.askstring(
                'Keep file',
                'New name for this file:',
                initialvalue=p.name,
                parent=self.root,
            )
            if name is None:
                return
            name = name.strip()
            if (
                not name
                or name in {'.', '..'}
                or any(c in name for c in '/\\<>:"|?*')
                or any(ord(c) < 32 for c in name)
                or name.endswith('.')
            ):
                messagebox.showerror(
                    'Invalid filename', 'Enter a valid filename without a folder path.'
                )
                return
            if not Path(name).suffix and p.suffix:
                name += p.suffix
        renamed = p.with_name(name) if name != p.name else None
        try:
            dest = unique_path(prepare_category(self.output, category) / name, start=2)
            if linked:
                if not p.is_file() or p.is_symlink():
                    raise OSError('The original file is no longer available.')
                if renamed is not None:
                    self.preview.release_preview()
                link_file(renamed or p, dest)
                if renamed is not None:
                    try:
                        rename_without_overwriting(p, renamed)
                    except OSError:
                        dest.unlink()
                        raise
            else:
                self.preview.release_preview()
                shutil.move(str(p), str(dest))
        except Exception as e:
            messagebox.showerror('Could not record decision', str(e), parent=self.root)
            self.show()
            return
        self.history.append((p, dest, linked, renamed))
        self.files.pop(self.index)
        self.all_files.remove(p)
        self.index = min(self.index, max(0, len(self.files) - 1))
        if self.on_files_changed is not None:
            self.on_files_changed()
        self.show()

    @busy_operation('Restoring file...')
    def undo(self):
        if not self.history:
            return
        original, dest, linked, renamed = self.history[-1]
        if not linked and (original.exists() or original.is_symlink()):
            messagebox.showerror(
                'Undo blocked', 'Original path already exists. Nothing overwritten.'
            )
            return
        try:
            if linked:
                if not dest.is_symlink() or dest.resolve() != (renamed or original):
                    raise OSError('The decision link has changed.')
                if renamed is None:
                    dest.unlink()
                else:
                    if not renamed.is_file() or renamed.is_symlink():
                        raise OSError('The renamed file is no longer available.')
                    self.preview.release_preview()
                    rename_without_overwriting(renamed, original)
                    try:
                        dest.unlink()
                    except OSError:
                        rename_without_overwriting(original, renamed)
                        raise
            else:
                original.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(dest), str(original))
        except Exception as e:
            messagebox.showerror('Undo failed', str(e))
            return
        self.history.pop()
        if self.on_files_changed is not None:
            self.on_files_changed()
        self.refresh_files(preferred_path=original)


if __name__ == '__main__':
    settings = settings_from_args('Review and sort recovered files.')
    root = tk.Tk()
    App(root, settings)
    root.mainloop()
