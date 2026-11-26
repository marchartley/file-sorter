"""Shared locations for sorter decisions and quarantined duplicates."""

import os
from pathlib import Path
from tkinter import filedialog, messagebox, ttk


DEFAULT_OUTPUT = '_reviewed_files'
OUTPUT_MARKER = '.file-sorter-output'
OUTPUT_NAMES = {DEFAULT_OUTPUT, '_sorted_files', '.duplicate_finder_quarantine'}
CATEGORIES = ('Deleted', 'Duplicates', 'Kept', 'Uncertain')
LINK_CATEGORIES = ('Kept', 'Uncertain')


def is_output_directory(path, output=None):
    return (
        path == output or path.name in OUTPUT_NAMES or (path / OUTPUT_MARKER).is_file()
    )


def validate_source(path):
    source = Path(path).expanduser().resolve()
    if not source.is_dir():
        raise ValueError(f'Source folder does not exist: {source}')
    if any(is_output_directory(folder) for folder in (source, *source.parents)):
        raise ValueError('Choose a source folder outside the review output.')
    return source


def prepare_category(output, category):
    if category not in CATEGORIES:
        raise ValueError(f'Unknown output category: {category}')
    if output.resolve() != output:
        raise OSError(f'Output folder has moved or become a symbolic link: {output}')
    output.mkdir(parents=True, exist_ok=True)
    for name in CATEGORIES:
        path = output / name
        if path.resolve() != path:
            raise OSError(f'Unsafe output subfolder: {path}')
        path.mkdir(exist_ok=True)
    marker = output / OUTPUT_MARKER
    try:
        marker.touch(exist_ok=False)
    except FileExistsError:
        if marker.is_symlink() or not marker.is_file():
            raise OSError(f'Unsafe output marker: {marker}') from None
    return output / category


def reviewed_files(output):
    paths = set()
    for category in LINK_CATEGORIES:
        folder = output / category
        if not folder.is_dir() or folder.resolve() != folder:
            continue
        for link in folder.iterdir():
            if link.is_symlink():
                try:
                    paths.add(link.resolve(strict=True))
                except (OSError, RuntimeError):
                    continue
    return paths


def link_file(source, destination):
    try:
        target = os.path.relpath(source, destination.parent)
    except ValueError:  # Different drives on Windows.
        target = source
    destination.symlink_to(target)


class OutputPicker(ttk.Frame):
    def __init__(self, parent, on_change):
        super().__init__(parent, padding=(8, 0, 8, 6))
        self.on_change = on_change
        self.button = ttk.Button(self, text='Change output...', command=self.choose)
        self.button.pack(side='left')
        self.label = ttk.Label(self, wraplength=800)
        self.label.pack(side='left', padx=8, fill='x', expand=True)
        self.show_path(None, None)

    def show_path(self, source, output):
        self.source = source
        self.output = output
        self.button.configure(state='normal' if source is not None else 'disabled')
        self.label.configure(
            text=(
                f'Review output: {output}\nDeleted, Duplicates, Kept (links), Uncertain (links)'
                if output
                else 'Review output: choose a source folder.'
            )
        )

    def choose(self):
        selected = filedialog.askdirectory(
            parent=self.winfo_toplevel(),
            initialdir=str(self.output if self.output.is_dir() else self.source),
        )
        if not selected:
            return
        output = Path(selected).resolve()
        if self.source.is_relative_to(output):
            messagebox.showerror(
                'Invalid output folder',
                'Choose a folder outside the source or a subfolder inside it.',
                parent=self.winfo_toplevel(),
            )
            return
        if any(is_output_directory(folder) for folder in output.parents):
            messagebox.showerror(
                'Invalid output folder',
                'Choose a review output folder outside existing review outputs.',
                parent=self.winfo_toplevel(),
            )
            return
        if output != self.output:
            self.on_change(output)
