#!/usr/bin/env python3
"""Exact duplicate finder. Python 3.10+, Tkinter. Optional preview dependencies."""

import os
import stat
import subprocess
import sys
import hashlib
import time
import queue
import threading
import uuid
import json
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

from src.file_paths import walk_files
from src.file_preview import PreviewPane
from src.preview_settings import settings_from_args
from src.review_output import (
    DEFAULT_OUTPUT,
    OutputPicker,
    is_output_directory,
    prepare_category,
    reviewed_files,
    validate_source,
)

CHUNK = 1024 * 1024


class Cancelled(Exception):
    pass


@dataclass(frozen=True)
class File:
    path: Path
    size: int
    mtime: int
    ctime: int
    dev: int
    ino: int

    @classmethod
    def read(cls, p):
        s = p.lstat()
        if not stat.S_ISREG(s.st_mode):
            raise OSError('Not a regular file')
        return cls(p, s.st_size, s.st_mtime_ns, s.st_ctime_ns, s.st_dev, s.st_ino)

    def check(self):
        if File.read(self.path) != self:
            raise OSError(f'File changed since scan: {self.path}')

    def opened(self, f):
        s = os.fstat(f.fileno())
        if (s.st_size, s.st_mtime_ns, s.st_ctime_ns, s.st_dev, s.st_ino) != (
            self.size,
            self.mtime,
            self.ctime,
            self.dev,
            self.ino,
        ):
            raise OSError(f'File changed: {self.path}')


def check_cancel(cancel):
    if cancel.is_set():
        raise Cancelled()


def digest(f, cancel, advance):
    f.check()
    h = hashlib.sha256()
    with f.path.open('rb') as stream:
        f.opened(stream)
        while True:
            check_cancel(cancel)
            data = stream.read(CHUNK)
            if not data:
                break
            h.update(data)
            advance(len(data))
        f.opened(stream)
    f.check()
    return h.digest()


def equal(a, b, cancel):
    a.check()
    b.check()
    with a.path.open('rb') as x, b.path.open('rb') as y:
        a.opened(x)
        b.opened(y)
        while True:
            check_cancel(cancel)
            u, v = x.read(CHUNK), y.read(CHUNK)
            if u != v:
                return False
            if not u:
                break
        a.opened(x)
        b.opened(y)
    a.check()
    b.check()
    return True


def scan(root, cancel, emit, *, output=None):
    output = root / DEFAULT_OUTPUT if output is None else output
    sizes = defaultdict(list)
    errors = []
    count = 0
    last = 0

    def err(e):
        errors.append(str(e))

    protected = reviewed_files(output)
    for path in walk_files(
        root,
        skip_directory=lambda path: is_output_directory(path, output),
        skip_junctions=True,
        on_error=err,
        check_cancel=lambda: check_cancel(cancel),
    ):
        try:
            file = File.read(path)
            sizes[file.size].append(file)
            count += 1
        except OSError as error:
            err(f'{path}: {error}')
        now = time.monotonic()
        if now - last > 0.15:
            emit('discover', count)
            last = now
    candidates = [f for group in sizes.values() if len(group) > 1 for f in group]
    total = sum(max(1, f.size) for f in candidates)
    done = 0
    start = time.monotonic()
    last = 0

    def advance(n):
        nonlocal done, last
        done += n
        now = time.monotonic()
        if now - last > 0.15:
            eta = (now - start) * (total - done) / done if done else None
            emit('hash', (done, total, eta))
            last = now

    hashes = defaultdict(list)
    for f in candidates:
        check_cancel(cancel)
        before = done
        try:
            hashes[(f.size, digest(f, cancel, advance))].append(f)
        except OSError as e:
            err(f'{f.path}: {e}')
        advance(max(1, f.size) - (done - before))
    groups = []
    for bucket in hashes.values():
        check_cancel(cancel)
        if len(bucket) < 2:
            continue
        if time.monotonic() - last > 0.15:
            emit('verify', len(groups))
            last = time.monotonic()
        partitions = []
        for f in sorted(
            bucket,
            key=lambda f: (
                f.path not in protected,
                f.mtime,
                len(f.path.parts),
                str(f.path).casefold(),
                str(f.path),
            ),
        ):
            try:
                f.check()
                for g in partitions:
                    if equal(g[0], f, cancel):
                        g.append(f)
                        break
                else:
                    partitions.append([f])
            except OSError as e:
                err(f'{f.path}: {e}')
        groups.extend(g for g in partitions if len(g) > 1)
    groups.sort(key=lambda g: (-g[0].size * (len(g) - 1), str(g[0].path)))
    return groups, errors, count


def human(n):
    for unit in ('B', 'KiB', 'MiB', 'GiB', 'TiB'):
        if n < 1024 or unit == 'TiB':
            return f'{n:.1f} {unit}' if unit != 'B' else f'{n:.0f} B'
        n /= 1024


def reveal_files(paths):
    """Open the system file manager and request selection of the given files."""
    paths = [path.absolute() for path in paths]
    if not paths:
        return
    for path in paths:
        if not path.is_file():
            raise FileNotFoundError(f'File is no longer available: {path}')

    if sys.platform == 'win32':
        for path in paths:
            # Explorer parses the comma and quotes in the raw command line.
            subprocess.Popen(f'explorer.exe /select,"{path}"')
    elif sys.platform == 'darwin':
        subprocess.Popen(['open', '-R', *(str(path) for path in paths)])
    else:
        uris = [path.as_uri() for path in paths]
        try:
            subprocess.run(
                [
                    'gdbus',
                    'call',
                    '--session',
                    '--timeout',
                    '2',
                    '--dest',
                    'org.freedesktop.FileManager1',
                    '--object-path',
                    '/org/freedesktop/FileManager1',
                    '--method',
                    'org.freedesktop.FileManager1.ShowItems',
                    repr(uris),
                    "''",
                ],
                check=True,
                capture_output=True,
                timeout=3,
            )
            return
        except (OSError, subprocess.SubprocessError):
            # Some desktops can open folders but do not implement ShowItems.
            for folder in dict.fromkeys(path.parent for path in paths):
                subprocess.Popen(['xdg-open', str(folder)])


def quarantine(root, keeper, copies, cancel, *, output=None, protected=None):
    """Rename on same filesystem only; never overwrite or permanently erase."""
    output = root / DEFAULT_OUTPUT if output is None else output
    if protected is None:
        protected = reviewed_files(output)
    moved = []
    errors = []
    quarantine_dir = None
    for f in copies:
        try:
            check_cancel(cancel)
            if f.path in protected:
                raise OSError('File is marked Kept or Uncertain')
            if not equal(keeper, f, cancel):
                raise OSError('Content no longer matches keeper')
            if not f.path.resolve().is_relative_to(root):
                raise OSError('Path outside source folder')
            # A private unique directory avoids destination-name collisions.
            if quarantine_dir is None:
                quarantine_dir = prepare_category(output, 'Duplicates')
            if quarantine_dir.stat().st_dev != f.dev:
                raise OSError('Duplicate quarantine must be on the same filesystem.')
            slot = quarantine_dir / uuid.uuid4().hex
            slot.mkdir()
            dest = slot / 'file'
            (slot / 'restore.json').write_text(
                json.dumps({'original': str(f.path)}, ensure_ascii=True),
                encoding='utf-8',
            )
            keeper.check()
            f.check()
            os.rename(f.path, dest)  # deliberately no cross-device copy/delete fallback
            moved.append((f, dest))
        except Cancelled:
            break
        except OSError as e:
            errors.append(f'{f.path}: {e}')
    return moved, errors


def quarantine_groups(root, groups, cancel, *, output=None):
    output = root / DEFAULT_OUTPUT if output is None else output
    protected = reviewed_files(output)
    moved = []
    errors = []
    for keeper, copies in groups:
        if cancel.is_set():
            break
        group_moved, group_errors = quarantine(
            root, keeper, copies, cancel, output=output, protected=protected
        )
        moved.extend(group_moved)
        errors.extend(group_errors)
    return moved, errors


class App:
    def __init__(self, root, settings=None, *, container=None, on_update=None):
        self.root = root
        self.container = root if container is None else container
        self.on_update = on_update
        if container is None:
            root.title('Duplicate Finder')
            root.geometry('1200x760')
            root.minsize(850, 520)
        self.folder = None
        self.output = None
        self.groups = []
        self.index = 0
        self.history = []
        self.errors = []
        self.busy = False
        self.operation = None
        self.cancel = threading.Event()
        self.q = queue.Queue()
        self.angle = 0
        top = ttk.Frame(self.container, padding=10)
        top.pack(fill='x')
        self.open_btn = None
        if container is None:
            self.open_btn = ttk.Button(top, text='Open folder...', command=self.open)
            self.open_btn.pack(side='left')
            self.output_picker = OutputPicker(self.container, self.set_output)
            self.output_picker.pack(fill='x')
        else:
            self.output_picker = None
        self.cancel_btn = ttk.Button(
            top, text='Cancel', command=lambda: self.cancel.set(), state='disabled'
        )
        self.cancel_btn.pack(side='left', padx=8)
        self.spinner = tk.Canvas(top, width=26, height=26, highlightthickness=0)
        self.spinner.pack(side='left')
        self.status = tk.StringVar(value='Choose a folder to scan recursively.')
        ttk.Label(top, textvariable=self.status).pack(side='left', padx=8)
        self.progress = ttk.Progressbar(self.container, mode='determinate')
        self.progress.pack(fill='x', padx=10)
        summary_bar = ttk.Frame(self.container, padding=10)
        summary_bar.pack(fill='x')
        self.confident_btn = ttk.Button(
            summary_bar, text='I feel confident', command=self.delete_all_groups
        )
        self.confident_btn.pack(side='right')
        self.summary = tk.StringVar()
        ttk.Label(summary_bar, textvariable=self.summary).pack(
            side='left', fill='x', expand=True
        )
        panes = ttk.Panedwindow(self.container, orient='horizontal')
        panes.pack(fill='both', expand=True, padx=10)
        left = ttk.Labelframe(panes, text='Original / file to retain', padding=10)
        right = ttk.Labelframe(
            panes, text='Identical copies (select one or more)', padding=10
        )
        panes.add(left, weight=1)
        panes.add(right, weight=2)
        self.original = tk.Text(left, height=7, wrap='word')
        self.original.pack(fill='x')
        self.original.configure(state='disabled')
        self.reveal_original_btn = ttk.Button(
            left, text='Open containing directory', command=self.reveal_original
        )
        self.reveal_original_btn.pack(anchor='w', pady=(6, 0))
        self.preview = PreviewPane(left, settings=settings, for_duplicates=True)
        self.preview.frame.pack(fill='both', expand=True, pady=10)
        self.reveal_copies_btn = ttk.Button(
            right, text='Open containing directory', command=self.reveal_copies
        )
        self.reveal_copies_btn.pack(side='bottom', anchor='w', pady=(6, 0))
        self.tree = ttk.Treeview(
            right, columns=('path', 'date'), show='headings', selectmode='extended'
        )
        self.tree.heading('path', text='Relative path')
        self.tree.heading('date', text='Modified')
        self.tree.column('path', width=480)
        self.tree.column('date', width=145, stretch=False)
        self.tree.bind('<<TreeviewSelect>>', self.update_reveal_buttons)
        sy = ttk.Scrollbar(right, command=self.tree.yview)
        sx = ttk.Scrollbar(right, orient='horizontal', command=self.tree.xview)
        self.tree.configure(yscrollcommand=sy.set, xscrollcommand=sx.set)
        sy.pack(side='right', fill='y')
        sx.pack(side='bottom', fill='x')
        self.tree.pack(fill='both', expand=True)
        bar = ttk.Frame(self.container, padding=10)
        bar.pack(fill='x')
        self.buttons = []
        for label, fn in [
            ('Previous', lambda: self.navigate(-1)),
            ('Keep all / next', lambda: self.navigate(1)),
            ('Make selected original', self.promote),
            ('Delete selected', lambda: self.delete(False)),
            ('Delete all copies', lambda: self.delete(True)),
            ('Undo last deletion', self.undo),
            ('Scan warnings', self.show_errors),
        ]:
            b = ttk.Button(bar, text=label, command=fn)
            b.pack(side='left', padx=3)
            self.buttons.append(b)
        ttk.Label(
            self.container,
            text='Delete moves files to a recoverable quarantine. No permanent erasure. Oldest modified file is suggested as original.',
            padding=8,
        ).pack(fill='x')
        root.after(75, self.poll)
        self.show()
        if container is None:
            root.protocol('WM_DELETE_WINDOW', self.close)
            root.after(200, self.open)

    def open(self):
        if self.busy:
            return
        path = filedialog.askdirectory(parent=self.root)
        if not path:
            return
        try:
            folder = validate_source(path)
        except (OSError, ValueError, RuntimeError) as error:
            messagebox.showerror('Invalid source folder', str(error), parent=self.root)
            return
        self.scan_folder(folder)

    def set_output(self, output):
        self.scan_folder(self.folder, output=output)

    def scan_folder(self, folder, *, output=None):
        self.folder = folder
        self.output = folder / DEFAULT_OUTPUT if output is None else output
        output = self.output
        if self.output_picker is not None:
            self.output_picker.show_path(folder, output)
        self.groups = []
        self.index = 0
        self.errors = []
        self.show()
        self.start(
            'Scanning folders...',
            lambda: scan(
                folder,
                self.cancel,
                lambda k, v: self.q.put((k, v)),
                output=output,
            ),
            'scan_done',
        )

    def start(self, label, fn, event):
        self.busy = True
        self.operation = event
        self.cancel = threading.Event()
        self.status.set(label)
        self.progress.configure(value=0)
        self.update_controls()
        if self.on_update is not None:
            self.on_update('started', event)

        def worker():
            try:
                self.q.put((event, fn()))
            except Cancelled:
                self.q.put(('cancelled', None))
            except Exception as e:
                self.q.put(('error', str(e)))

        threading.Thread(target=worker, daemon=True).start()

    def poll(self):
        for _ in range(100):
            try:
                k, v = self.q.get_nowait()
            except queue.Empty:
                break
            if k == 'discover':
                self.status.set(f'Discovering files... {v:,} found')
            elif k == 'hash':
                done, total, eta = v
                self.progress.configure(value=100 * done / max(1, total))
                self.status.set(
                    f'Hashing {human(done)} / {human(total)} - ETA {int(max(0, eta))} s'
                    if eta is not None
                    else 'Hashing...'
                )
            elif k == 'verify':
                self.status.set(f'Verifying exact contents... {v} groups confirmed')
            else:
                operation = self.operation
                self.operation = None
                self.busy = False
                if operation == 'scan_done' and self.cancel.is_set():
                    k, v = 'cancelled', None
                self.progress.configure(value=100 if k == 'scan_done' else 0)
                if k == 'scan_done':
                    self.groups, self.errors, count = v
                    self.status.set(
                        f'Scanned {count:,} files; {len(self.errors)} warnings'
                    )
                    self.show()
                elif k == 'delete_done':
                    self.finish_deletion(*v)
                elif k == 'cancelled':
                    self.status.set('Scan cancelled. No files changed.')
                elif k == 'error':
                    self.status.set('Operation failed')
                    if self.on_update is None or operation != 'scan_done':
                        messagebox.showerror('Error', v)
                self.update_controls()
                if self.on_update is not None:
                    self.on_update(k, v)
        self.spinner.delete('all')
        if self.busy:
            self.spinner.create_oval(4, 4, 22, 22, outline='#bbbbbb', width=2)
            self.spinner.create_arc(
                4,
                4,
                22,
                22,
                start=self.angle,
                extent=105,
                style='arc',
                outline='#2878bd',
                width=3,
            )
            self.angle = (self.angle - 30) % 360
        self.root.after(75, self.poll)

    def update_controls(self):
        if self.open_btn is not None:
            self.open_btn.configure(state='disabled' if self.busy else 'normal')
        if self.output_picker is not None:
            self.output_picker.button.configure(
                state='normal'
                if self.folder is not None and not self.busy
                else 'disabled'
            )
        self.cancel_btn.configure(state='normal' if self.busy else 'disabled')
        self.confident_btn.configure(
            state='normal' if self.groups and not self.busy else 'disabled'
        )
        for i, b in enumerate(self.buttons):
            enabled = not self.busy and (
                bool(self.groups)
                if i < 5
                else bool(self.history)
                if i == 5
                else bool(self.errors)
            )
            b.configure(state='normal' if enabled else 'disabled')
        self.update_reveal_buttons()

    def update_reveal_buttons(self, event=None):
        reviewing = bool(self.groups) and not self.busy
        self.reveal_original_btn.configure(state='normal' if reviewing else 'disabled')
        self.reveal_copies_btn.configure(
            state='normal' if reviewing and self.tree.selection() else 'disabled'
        )

    def reveal_original(self):
        self.reveal([self.groups[self.index][0].path])

    def reveal_copies(self):
        group = self.groups[self.index]
        self.reveal([group[int(row)].path for row in self.tree.selection()])

    def reveal(self, paths):
        try:
            reveal_files(paths)
        except OSError as error:
            messagebox.showerror(
                'Could not open containing directory', str(error), parent=self.root
            )

    def show(self):
        self.tree.delete(*self.tree.get_children())
        self.original.configure(state='normal')
        self.original.delete('1.0', 'end')
        self.index = min(self.index, max(0, len(self.groups) - 1))
        copies = sum(len(g) - 1 for g in self.groups)
        size = sum(g[0].size * (len(g) - 1) for g in self.groups)
        self.summary.set(
            f'{len(self.groups)} groups, {copies} extra paths, {human(size)} logical duplicate data (not necessarily disk savings)'
        )
        if self.groups:
            g = self.groups[self.index]
            f = g[0]
            self.summary.set(
                f'Group {self.index + 1}/{len(self.groups)} - ' + self.summary.get()
            )
            self.original.insert(
                '1.0', f'{f.path}\n\nSize: {human(f.size)}\nModified: {self.date(f)}'
            )
            for i, c in enumerate(g[1:], 1):
                self.tree.insert(
                    '',
                    'end',
                    iid=str(i),
                    values=(str(c.path.relative_to(self.folder)), self.date(c)),
                )
        else:
            self.original.insert('1.0', 'No duplicate groups to review.')
        self.show_preview()
        self.original.configure(state='disabled')
        self.update_controls()

    def show_preview(self):
        if self.container is self.root or self.container.winfo_ismapped():
            path = self.groups[self.index][0].path if self.groups else None
            self.preview.show(path)

    def date(self, f):
        return time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(f.mtime / 1e9))

    def navigate(self, delta):
        if self.groups:
            self.index = (self.index + delta) % len(self.groups)
            self.show()

    def promote(self):
        selected = self.tree.selection()
        if len(selected) != 1:
            messagebox.showinfo('Select a copy', 'Select exactly one copy to retain.')
            return
        g = self.groups[self.index]
        i = int(selected[0])
        g[0], g[i] = g[i], g[0]
        self.show()

    def delete(self, all_copies):
        g = self.groups[self.index]
        copies = g[1:] if all_copies else [g[int(i)] for i in self.tree.selection()]
        if not copies:
            return
        # if not messagebox.askyesno('Confirm deletion',f'Move {len(copies)} copies to quarantine?\n\nRetain:\n{g[0].path}'):return
        self.start_deletion([(g[0], copies)])

    def delete_all_groups(self):
        if self.busy or not self.groups:
            return
        groups = [(group[0], group[1:]) for group in self.groups]
        count = sum(len(copies) for _, copies in groups)
        if messagebox.askyesno(
            'Confirm bulk quarantine',
            f'Move up to {count:,} duplicate files from {len(groups):,} groups to quarantine?\n\n'
            'The current original and files marked Kept or Uncertain will stay in place. '
            'You can undo this batch.',
            parent=self.root,
            default=messagebox.NO,
        ):
            self.start_deletion(groups)

    def start_deletion(self, groups):
        folder = self.folder
        output = self.output
        self.start(
            'Rechecking and moving copies...',
            lambda: quarantine_groups(folder, groups, self.cancel, output=output),
            'delete_done',
        )

    def finish_deletion(self, moved, errors):
        self.errors.extend(errors)
        if moved:
            self.history.append((self.folder, moved))
            removed = {file.path for file, _ in moved}
            remaining = []
            previous_index = self.index
            for index, group in enumerate(self.groups):
                group = [file for file in group if file.path not in removed]
                if len(group) > 1:
                    remaining.append(group)
                elif index < previous_index:
                    self.index -= 1
            self.groups = remaining
        prefix = 'Cancelled. ' if self.cancel.is_set() else ''
        self.status.set(
            f'{prefix}Quarantined {len(moved):,} files. {len(errors):,} errors.'
        )
        self.show()
        if errors:
            messagebox.showwarning(
                'Some files not moved', '\n'.join(errors[:8]), parent=self.root
            )

    def undo(self):
        folder, moved = self.history[-1]
        failures = []
        restored = []
        for f, d in reversed(moved):
            try:
                if f.path.exists() or f.path.is_symlink():
                    raise OSError('Original path occupied')
                if (
                    not f.path.parent.is_dir()
                    or not f.path.parent.resolve().is_relative_to(folder)
                ):
                    raise OSError('Original parent missing or unsafe')
                os.rename(d, f.path)
                restored.append((f, d))
            except OSError as e:
                failures.append(f'{f.path}: {e}')
        remaining = [x for x in moved if x not in restored]
        if remaining:
            self.history[-1] = (folder, remaining)
        else:
            self.history.pop()
        self.status.set(f'Restored {len(restored)} files. Rescan to refresh results.')
        self.groups = []
        self.show()
        if restored and self.on_update is not None:
            self.on_update('undo_done', restored)
        if failures:
            messagebox.showwarning('Undo incomplete', '\n'.join(failures[:8]))

    def show_errors(self):
        w = tk.Toplevel(self.root)
        w.title('Scan and operation warnings')
        t = tk.Text(w, wrap='word', width=100, height=25)
        t.pack(fill='both', expand=True)
        t.insert('1.0', '\n'.join(self.errors))
        t.configure(state='disabled')

    def close(self):
        if self.busy:
            messagebox.showinfo(
                'Operation running',
                'Cancel and wait for the current operation to finish before closing.',
            )
            return
        if not self.preview.can_close():
            return
        self.preview.clear()
        self.root.destroy()


if __name__ == '__main__':
    settings = settings_from_args('Find and review exact duplicate files.')
    root = tk.Tk()
    App(root, settings)
    root.mainloop()
