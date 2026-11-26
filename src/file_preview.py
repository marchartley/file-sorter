"""File previews shared by the sorter and duplicate finder."""

import io
from importlib.util import find_spec
import re
import struct
import sqlite3
import subprocess
import sys
import threading
import time
import queue
import tempfile
import shutil
import tarfile
import webbrowser
import zipfile
from pathlib import Path
import tkinter as tk
from tkinter import ttk, messagebox

from src.preview_settings import extension, load_preview_settings
from src.render_3d import F3D_MISSING_EXIT, F3D_REQUIREMENT

LIBREOFFICE_DOWNLOAD = 'https://www.libreoffice.org/download/'


def find_libreoffice():
    executable = shutil.which('libreoffice') or shutil.which('soffice')
    if executable:
        return executable
    for path in (
        Path('C:/Program Files/LibreOffice/program/soffice.exe'),
        Path('/Applications/LibreOffice.app/Contents/MacOS/soffice'),
    ):
        if path.is_file():
            return str(path)
    return None


def archive_names(p):
    if zipfile.is_zipfile(p):
        with zipfile.ZipFile(p) as z:
            for item in z.infolist():
                yield item.filename, item.is_dir(), item.file_size
    elif tarfile.is_tarfile(p):
        with tarfile.open(p, 'r:*') as t:
            for item in t:
                yield item.name, item.isdir(), item.size
    elif extension(p) == '7z':
        import py7zr

        with py7zr.SevenZipFile(p) as z:
            for item in z.list():
                yield item.filename, item.is_directory, item.uncompressed
    elif extension(p) == 'rar':
        import rarfile

        with rarfile.RarFile(p) as z:
            for item in z.infolist():
                yield item.filename, item.isdir(), item.file_size
    elif extension(p) in {'gz', 'bz2', 'xz'}:
        yield p.stem, False, None
    else:
        raise ValueError('Unrecognized or damaged archive')


def convert_office(exe, path, workspace, results, cancelled):
    """Convert an independent snapshot; never access the recovered original."""
    try:
        with workspace:
            if cancelled.is_set():
                return
            folder = Path(workspace.name)
            with subprocess.Popen(
                [
                    exe,
                    '-env:UserInstallation=' + (folder / 'profile').as_uri(),
                    '--headless',
                    '--convert-to',
                    'pdf',
                    '--outdir',
                    str(folder),
                    str(path),
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            ) as proc:
                deadline = time.monotonic() + 35
                try:
                    while True:
                        if cancelled.is_set():
                            return
                        if time.monotonic() >= deadline:
                            raise TimeoutError('LibreOffice conversion timed out')
                        try:
                            out, err = proc.communicate(timeout=0.2)
                            break
                        except subprocess.TimeoutExpired:
                            continue
                    if proc.returncode:
                        raise ValueError(
                            err.decode(errors='replace')
                            or 'LibreOffice conversion failed'
                        )
                finally:
                    if proc.poll() is None:
                        proc.kill()
                        proc.wait()
            if cancelled.is_set():
                return
            pdf = folder / (path.stem + '.pdf')
            if pdf.stat().st_size > 256 * 1024 * 1024:
                raise ValueError('Converted PDF exceeds the 256 MB preview limit')
            data = pdf.read_bytes()
        if not cancelled.is_set():
            results.put((data, None))
    except Exception as exc:
        if not cancelled.is_set():
            results.put((None, str(exc)))


class PreviewPane:
    def __init__(
        self, parent, *, settings=None, on_loading_changed=None, for_duplicates=False
    ):
        self.root = parent.winfo_toplevel()
        self.on_loading_changed = on_loading_changed
        self.settings = settings if settings is not None else load_preview_settings()
        self.image_pixel_limit = (
            self.settings.limits.duplicate_image_pixels
            if for_duplicates
            else self.settings.limits.sorter_image_pixels
        )
        self.loading = False
        self.office_poll = None
        self.office_cancel = None
        self.office_path = None
        self.libreoffice_install_button = None
        self.model_poll = None
        self.model_process = None
        self.model_workspace = None
        self.model_path = None
        self.install_name = None
        self.f3d_install_button = None
        self.doc = None
        self.image = None
        self.photo = None
        self.zoom = 1.0
        self.page = 0
        self.page_info = tk.StringVar(master=parent)

        frame = ttk.Frame(parent)
        bar = ttk.Frame(frame, padding=4)
        bar.pack(side='bottom', fill='x')
        ttk.Button(
            bar, text='Prev page', width=9, command=lambda: self.change_page(-1)
        ).pack(side='left')
        ttk.Label(bar, textvariable=self.page_info, width=9, anchor='center').pack(
            side='left'
        )
        ttk.Button(
            bar, text='Next page', width=9, command=lambda: self.change_page(1)
        ).pack(side='left')
        ttk.Button(
            bar, text='Zoom in', width=8, command=lambda: self.change_zoom(1.25)
        ).pack(side='right')
        ttk.Button(
            bar, text='Zoom out', width=8, command=lambda: self.change_zoom(0.8)
        ).pack(side='right')
        self.viewer_host = ttk.Frame(frame)
        self.viewer_host.pack(fill='both', expand=True)
        self.viewer = ttk.Frame(self.viewer_host, padding=8)
        self.viewer.place(relwidth=1, relheight=1)
        self.frame = frame

    def set_loading(self, loading):
        if self.loading == loading:
            return
        self.loading = loading
        if self.on_loading_changed is not None:
            self.on_loading_changed(loading)

    def show(self, path=None):
        self.replace_preview(lambda: self.build_preview(path))

    def build_preview(self, path):
        self.clear()
        self.zoom = 1.0
        self.page = 0
        if path is None:
            return
        try:
            preview = self.settings.preview_for(path)
            renderers = {
                '3d': self.show_model,
                'auto': self.show_fallback,
                'none': self.show_disabled,
                'hex': self.show_hex,
                'image': self.show_image,
                'archive': self.show_archive,
                'pdf': self.show_pdf,
                'office': self.show_office,
                'text': self.show_text,
                'sqlite': self.show_sqlite,
                'font': self.show_font,
                'xml': self.show_xml,
                'fbx': self.show_fbx,
            }
            renderers[preview](path)
        except Exception as error:
            self.clear()
            self.text(f'Preview unavailable: {error}')

    def show_image(self, path):
        from PIL import Image, ImageOps

        with Image.open(path) as image:
            if (
                self.image_pixel_limit is not None
                and image.width * image.height > self.image_pixel_limit
            ):
                raise ValueError('Image exceeds preview size limit')
            self.image = ImageOps.exif_transpose(image).convert('RGBA')
        self.make_canvas()
        self.draw_image()

    def show_pdf(self, path):
        import pymupdf

        self.doc = pymupdf.open(path)
        if self.doc.needs_pass:
            raise ValueError('Password-protected PDF')
        if not len(self.doc):
            raise ValueError('Empty PDF')
        self.make_canvas()
        self.render_pdf()

    def show_disabled(self, path):
        self.text('Preview disabled for this file type.')

    def show_text(self, path):
        self.show_fallback(path, force_text=True)

    def show_hex(self, path):
        with path.open('rb') as stream:
            self.hex_bytes(stream.read(512))

    def hex_bytes(self, data):
        rows = [
            f'{i:08x}  {data[i : i + 16].hex(" ")}'
            for i in range(0, min(len(data), 512), 16)
        ]
        self.text('First 512 bytes (hexadecimal):\n' + '\n'.join(rows))

    def show_fallback(self, path, *, force_text=False):
        # Recovered files and duplicate copies can have missing or misleading extensions.
        try:
            from PIL import UnidentifiedImageError
        except ImportError:
            pass
        else:
            try:
                self.show_image(path)
            except UnidentifiedImageError:
                pass
            else:
                return

        limit = self.settings.limits.text_bytes
        with path.open('rb') as stream:
            data = stream.read(max(4096, limit + 1))
        sample = data[:4096]
        utf16 = data.startswith((b'\xff\xfe', b'\xfe\xff'))
        control_bytes = sum(byte < 9 or 13 < byte < 32 for byte in sample)
        looks_like_text = (
            sample
            and b'\x00' not in sample
            and control_bytes < max(1, len(sample) * 0.05)
        )
        if force_text or utf16 or looks_like_text:
            encoding = 'utf-16' if utf16 else 'utf-8-sig'
            preview = data[:limit].decode(encoding, errors='replace')
            if len(data) > limit:
                preview += '\n\n[Preview truncated]'
            self.text(preview)
        else:
            self.hex_bytes(data)

    def release_preview(self):
        self.release_model()
        self.model_path = None
        self.f3d_install_button = None
        self.office_path = None
        self.libreoffice_install_button = None
        if self.office_poll is not None:
            self.root.after_cancel(self.office_poll)
            self.office_poll = None
        if self.office_cancel is not None:
            self.office_cancel.set()
            self.office_cancel = None
        self.set_loading(False)
        if self.doc is not None:
            self.doc.close()
            self.doc = None

    def clear(self):
        self.release_preview()
        self.image = self.photo = None
        self.page_info.set('')
        for child in self.viewer.winfo_children():
            child.destroy()

    def replace_preview(self, build):
        # Keep the previous widgets AND Tk image alive until the replacement
        # has been laid out and populated. Never expose an empty canvas.
        old_viewer, old_photo = self.viewer, self.photo
        self.viewer = ttk.Frame(self.viewer_host, padding=8)
        self.viewer.place(relwidth=1, relheight=1)
        self.viewer.lower(old_viewer)
        try:
            build()
            self.root.update_idletasks()
        finally:
            self.viewer.lift()
            old_viewer.destroy()
            # old_photo remains referenced until this function returns.

    def text(self, value):
        frame = ttk.Frame(self.viewer)
        frame.pack(fill='both', expand=True)
        w = tk.Text(frame, wrap='none', font='TkFixedFont')
        sy = ttk.Scrollbar(frame, command=w.yview)
        sx = ttk.Scrollbar(frame, orient='horizontal', command=w.xview)
        w.configure(yscrollcommand=sy.set, xscrollcommand=sx.set)
        sy.pack(side='right', fill='y')
        sx.pack(side='bottom', fill='x')
        w.pack(fill='both', expand=True)
        w.insert('1.0', value)
        w.configure(state='disabled')

    def make_canvas(self):
        frame = ttk.Frame(self.viewer)
        frame.pack(fill='both', expand=True)
        self.canvas = tk.Canvas(frame, background='#303030', highlightthickness=0)
        sy = ttk.Scrollbar(frame, command=self.canvas.yview)
        sx = ttk.Scrollbar(frame, orient='horizontal', command=self.canvas.xview)
        self.canvas.configure(yscrollcommand=sy.set, xscrollcommand=sx.set)
        sy.pack(side='right', fill='y')
        sx.pack(side='bottom', fill='x')
        self.canvas.pack(fill='both', expand=True)
        self.root.update_idletasks()

    def draw_image(self):
        if self.image is None:
            return
        from PIL import Image, ImageTk

        w, h = self.image.size
        scale = (
            min(
                max(1, self.canvas.winfo_width()) / w,
                max(1, self.canvas.winfo_height()) / h,
                1,
            )
            * self.zoom
        )
        scale = min(scale, 6000 / max(w, h))
        display = self.image.resize(
            (max(1, int(w * scale)), max(1, int(h * scale))), Image.Resampling.LANCZOS
        )
        photo = ImageTk.PhotoImage(display)
        items = self.canvas.find_withtag('preview_image')
        if items:
            self.canvas.itemconfigure(items[0], image=photo)
        else:
            self.canvas.create_image(
                0, 0, image=photo, anchor='nw', tags=('preview_image',)
            )
        self.photo = photo
        self.canvas.configure(scrollregion=(0, 0, *display.size))

    def render_pdf(self):
        import pymupdf
        from PIL import Image

        page = self.doc[self.page]
        scale = min(
            2.0,
            max(1, self.canvas.winfo_width()) / max(1, page.rect.width),
            max(1, self.canvas.winfo_height()) / max(1, page.rect.height),
        )
        scale = min(scale, 4000 / max(page.rect.width, page.rect.height))
        pix = page.get_pixmap(
            matrix=pymupdf.Matrix(scale, scale), colorspace=pymupdf.csRGB, alpha=False
        )
        self.image = Image.frombytes('RGB', (pix.width, pix.height), pix.samples)
        self.page_info.set(f'{self.page + 1} / {len(self.doc)}')
        self.draw_image()

    def change_page(self, delta):
        if self.doc is None:
            return
        self.page = min(max(0, self.page + delta), len(self.doc) - 1)
        try:
            self.render_pdf()
        except Exception as e:
            messagebox.showerror('PDF preview', str(e))

    def change_zoom(self, factor):
        if self.image is not None:
            self.zoom = min(8, max(0.2, self.zoom * factor))
            self.draw_image()

    def show_archive(self, p):
        frame = ttk.Frame(self.viewer)
        frame.pack(fill='both', expand=True)
        tree = ttk.Treeview(frame, columns=('size',), show='tree headings')
        tree.heading('#0', text='Archive contents')
        tree.heading('size', text='Bytes')
        tree.column('size', width=110, stretch=False)
        sy = ttk.Scrollbar(frame, command=tree.yview)
        tree.configure(yscrollcommand=sy.set)
        sy.pack(side='right', fill='y')
        tree.pack(fill='both', expand=True)
        limit = self.settings.limits.archive_entries
        nodes = {}
        count = 0
        gen = archive_names(p)
        try:
            for name, is_dir, size in gen:
                count += 1
                if count > limit or len(nodes) >= limit:
                    tree.insert(
                        '', 'end', text=f'[Preview limited to {limit:,} entries/nodes]'
                    )
                    break
                parts = [s for s in name.replace('\\', '/').split('/') if s]
                parent = ''
                for i, part in enumerate(parts[:100]):
                    key = tuple(parts[: i + 1])
                    last = i == len(parts) - 1
                    if key not in nodes:
                        if len(nodes) >= limit:
                            tree.insert(
                                '',
                                'end',
                                text=f'[Preview limited to {limit:,} entries/nodes]',
                            )
                            return
                        nodes[key] = tree.insert(
                            parent,
                            'end',
                            text=part,
                            values=(
                                size
                                if last and not is_dir and size is not None
                                else '',
                            ),
                            open=i == 0 and not last,
                        )
                    parent = nodes[key]
        finally:
            gen.close()
        if count == 0:
            tree.insert('', 'end', text='[Empty archive]')

    def show_xml(self, p):
        from defusedxml import ElementTree as ET

        with p.open('rb') as f:
            data = f.read(2_000_001)
        try:
            if len(data) > 2_000_000:
                raise ValueError('XML exceeds preview limit')
            root = ET.fromstring(data)
            # Avoid expanding huge trees in the GUI.
            lines = []
            stack = [(root, 0)]
            while stack and len(lines) < self.settings.limits.xml_nodes:
                node, depth = stack.pop()
                if depth > 80:
                    continue
                attrs = ' '.join(f'{k}={v!r}' for k, v in node.attrib.items())
                lines.append(
                    '  ' * depth
                    + '<'
                    + str(node.tag)
                    + (' ' + attrs if attrs else '')
                    + '> '
                    + (node.text or '').strip()[:500]
                )
                stack.extend((child, depth + 1) for child in reversed(list(node)))
            self.text(
                'XML structure (namespace names expanded)\n\n'
                + '\n'.join(lines)
                + ('\n[Preview limited]' if stack else '')
            )
        except Exception as e:
            self.text(
                f'XML structure unavailable: {e}\n\n'
                + data[: self.settings.limits.text_bytes].decode(
                    'utf-8-sig', errors='replace'
                )
            )

    def show_font(self, p):
        from PIL import Image, ImageDraw, ImageFont

        font = ImageFont.truetype(str(p), 42)
        im = Image.new('RGB', (1000, 650), 'white')
        d = ImageDraw.Draw(im)
        d.text(
            (25, 20),
            ' / '.join(font.getname()),
            font=ImageFont.truetype(str(p), 30),
            fill='black',
        )
        for y, size, line in [
            (95, 42, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ'),
            (160, 42, 'abcdefghijklmnopqrstuvwxyz'),
            (225, 42, '0123456789 !? @ # &'),
            (300, 36, 'The quick brown fox jumps over'),
            (350, 36, 'the lazy dog.'),
            (430, 36, 'À É È Ç Ö Ü ñ œ'),
            (510, 56, 'Aa Bb Cc 123'),
        ]:
            d.text((25, y), line, font=ImageFont.truetype(str(p), size), fill='black')
        self.image = im
        self.make_canvas()
        self.draw_image()

    def show_sqlite(self, p):
        frame = ttk.Frame(self.viewer)
        frame.pack(fill='both', expand=True)
        uri = p.resolve().as_uri() + '?mode=ro&immutable=1'
        with sqlite3.connect(uri, uri=True) as con:
            con.execute('PRAGMA trusted_schema=OFF')
            tables = con.execute(
                "SELECT name, sql FROM sqlite_master WHERE type='table' ORDER BY name LIMIT 1000"
            ).fetchall()
        tables = [
            (n, sql)
            for n, sql in tables
            if not (sql or '').upper().startswith('CREATE VIRTUAL TABLE')
        ]
        if not tables:
            ttk.Label(frame, text='No ordinary tables found.').pack()
            return
        ttk.Label(
            frame, text='Read-only database preview (first 100 rows; WAL not included)'
        ).pack(anchor='w')
        box = ttk.Combobox(frame, state='readonly', values=[n for n, _ in tables])
        box.pack(fill='x')
        box.current(0)
        area = ttk.Frame(frame)
        area.pack(fill='both', expand=True)

        def load(event=None):
            for child in area.winfo_children():
                child.destroy()
            try:
                name = box.get().replace('"', '""')
                with sqlite3.connect(uri, uri=True) as con:
                    con.execute('PRAGMA trusted_schema=OFF')
                    con.set_progress_handler(lambda: 1, 2_000_000)
                    cur = con.execute('SELECT * FROM "' + name + '" LIMIT 100')
                    headers = [c[0] for c in cur.description]
                    rows = cur.fetchall()
                ids = [str(i) for i in range(len(headers))]
                tree = ttk.Treeview(area, columns=ids, show='headings')
                for i, h in zip(ids, headers):
                    tree.heading(i, text=h)
                    tree.column(i, width=150, stretch=False)
                sy = ttk.Scrollbar(area, command=tree.yview)
                sx = ttk.Scrollbar(area, orient='horizontal', command=tree.xview)
                tree.configure(yscrollcommand=sy.set, xscrollcommand=sx.set)
                sy.pack(side='right', fill='y')
                sx.pack(side='bottom', fill='x')
                tree.pack(fill='both', expand=True)
                for row in rows:
                    tree.insert(
                        '',
                        'end',
                        values=[
                            ('[BLOB: %d bytes]' % len(v))
                            if isinstance(v, bytes)
                            else str(v)[:500]
                            for v in row
                        ],
                    )
            except Exception as e:
                ttk.Label(area, text=str(e)).pack()

        box.bind('<<ComboboxSelected>>', load)
        load()

    def show_office(self, p):
        # Show the embedded thumbnail BEFORE starting LibreOffice.
        self.office_path = p
        exe = find_libreoffice() if self.settings.office_conversion else None
        if exe:
            status = 'Loading full preview with LibreOffice...'
        elif self.settings.office_conversion:
            status = 'Install LibreOffice for a full Office preview.'
        else:
            status = 'Office conversion disabled. Showing embedded preview.'
        self.office_message = tk.StringVar(value=status)
        ttk.Label(self.viewer, textvariable=self.office_message, wraplength=900).pack(
            fill='x'
        )
        if not exe and self.settings.office_conversion:
            self.libreoffice_install_button = ttk.Button(
                self.viewer,
                text='Install LibreOffice',
                command=self.install_libreoffice,
            )
            self.libreoffice_install_button.pack(anchor='w', pady=6)
            self.update_install_buttons()
        thumbnail = False
        try:
            from PIL import Image

            with zipfile.ZipFile(p) as z:
                for name in (
                    'Thumbnails/thumbnail.png',
                    'docProps/thumbnail.jpeg',
                    'docProps/thumbnail.png',
                    'docProps/thumbnail.jpg',
                ):
                    if name in z.namelist() and z.getinfo(name).file_size < 10_000_000:
                        with Image.open(io.BytesIO(z.read(name))) as im:
                            self.image = im.convert('RGB')
                        thumbnail = True
                        break
        except Exception:
            pass
        if thumbnail:
            self.make_canvas()
            self.draw_image()
        else:
            ttk.Label(self.viewer, text='No embedded thumbnail available.').pack(
                pady=12
            )
        if not exe:
            if not thumbnail and zipfile.is_zipfile(p):
                try:
                    self.show_archive(p)
                except (OSError, zipfile.BadZipFile) as error:
                    self.text(f'Could not list document contents. {error}')
            return
        self.set_loading(True)
        results = queue.Queue()
        # Finish copying before enabling any operation that can move the source.
        workspace = None
        try:
            workspace = tempfile.TemporaryDirectory(prefix='photorec_preview_')
            snapshot = Path(workspace.name) / ('source' + p.suffix.lower())
            shutil.copyfile(p, snapshot)
            cancelled = threading.Event()
            self.office_cancel = cancelled
            threading.Thread(
                target=convert_office,
                args=(exe, snapshot, workspace, results, cancelled),
                daemon=False,
            ).start()
        except Exception as exc:
            if workspace is not None:
                workspace.cleanup()
            self.office_cancel = None
            self.set_loading(False)
            self.office_message.set('Full preview failed: ' + str(exc))
            if not thumbnail:
                try:
                    self.show_archive(p)
                except Exception as archive_error:
                    self.text(str(archive_error))
            return

        def poll():
            if self.office_cancel is not cancelled or cancelled.is_set():
                return
            self.office_poll = None
            try:
                data, error = results.get_nowait()
            except queue.Empty:
                self.office_poll = self.root.after(80, poll)
                return
            try:
                if error:
                    raise ValueError(error)
                import pymupdf

                doc = pymupdf.open(stream=data, filetype='pdf')
                if not len(doc):
                    doc.close()
                    raise ValueError('Empty converted PDF')

                def build_pdf():
                    self.clear()
                    self.doc = doc
                    self.make_canvas()
                    self.render_pdf()

                self.replace_preview(build_pdf)
            except Exception as exc:
                if self.doc is not None:
                    self.clear()
                    self.text('Preview unavailable: ' + str(exc))
                else:
                    self.office_message.set('Full preview failed: ' + str(exc))
                    if not thumbnail:
                        try:
                            self.show_archive(p)
                        except Exception as archive_error:
                            self.text(str(archive_error))
            finally:
                self.set_loading(False)
                self.office_cancel = None

        self.office_poll = self.root.after(80, poll)

    def release_model(self):
        if self.model_poll is not None:
            self.root.after_cancel(self.model_poll)
            self.model_poll = None
        if self.model_process is not None:
            if self.model_process.poll() is None:
                self.model_process.kill()
            self.model_process.wait()
            self.model_process = None
        if self.model_workspace is not None:
            self.model_workspace.cleanup()
            self.model_workspace = None

    def show_model(self, path):
        self.model_path = path
        status = ttk.Label(self.viewer, text='Rendering 3D preview...', wraplength=320)
        status.pack(fill='x')
        if self.install_name == 'F3D':
            self.offer_f3d_install(status)
            self.show_fbx_fallback(path)
            return
        self.model_workspace = tempfile.TemporaryDirectory(prefix='file_sorter_3d_')
        output = Path(self.model_workspace.name) / 'preview.png'
        renderer = Path(__file__).with_name('render_3d.py').resolve()
        self.model_process = subprocess.Popen(
            [sys.executable, str(renderer), str(path.absolute()), str(output)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
        self.set_loading(True)
        deadline = time.monotonic() + 20

        def poll():
            self.model_poll = None
            code = self.model_process.poll()
            if code is None and time.monotonic() < deadline:
                self.model_poll = self.root.after(80, poll)
                return
            try:
                if code is None:
                    raise TimeoutError('Rendering took longer than 20 seconds.')
                if code == F3D_MISSING_EXIT:
                    self.offer_f3d_install(status)
                    self.show_fbx_fallback(path)
                    return
                if code != 0:
                    error_file = output.with_suffix('.txt')
                    detail = (
                        error_file.read_text(encoding='utf-8')
                        if error_file.is_file()
                        else f'F3D exited with status {code}.'
                    )
                    raise RuntimeError(detail)
                from PIL import Image

                with Image.open(output) as image:
                    self.image = image.convert('RGBA')
                self.make_canvas()
                self.draw_image()
                status.destroy()
            except Exception as error:
                status.configure(text=f'3D preview unavailable. {error}')
                self.show_fbx_fallback(path)
            finally:
                self.release_model()
                self.set_loading(False)

        self.model_poll = self.root.after(80, poll)

    def show_fbx_fallback(self, path):
        if extension(path) == 'fbx':
            try:
                self.show_fbx(path)
            except (OSError, struct.error):
                pass

    def offer_f3d_install(self, status):
        status.configure(text='3D previews require the optional F3D Python package.')
        self.f3d_install_button = ttk.Button(
            self.viewer, text='Install F3D', command=self.install_f3d
        )
        self.f3d_install_button.pack(anchor='w', pady=6)
        self.update_install_buttons()

    def update_install_buttons(self):
        for name, button in (
            ('F3D', self.f3d_install_button),
            ('LibreOffice', self.libreoffice_install_button),
        ):
            if button is not None:
                button.configure(
                    text=f'Installing {name}...'
                    if self.install_name == name
                    else f'Install {name}',
                    state='disabled' if self.install_name else 'normal',
                )

    def install_libreoffice(self):
        if self.install_name is not None or self.office_path is None:
            return
        if find_libreoffice():
            self.show(self.office_path)
            return

        apt_get = Path('/usr/bin/apt-get')
        pkexec = Path('/usr/bin/pkexec')
        if sys.platform.startswith('linux') and apt_get.is_file() and pkexec.is_file():
            if messagebox.askyesno(
                'Install LibreOffice',
                'Install LibreOffice from your system package repositories? '
                'Your system may ask for administrator authorization.',
                parent=self.root,
                default=messagebox.NO,
            ):
                self.start_installation(
                    'LibreOffice',
                    [str(pkexec), str(apt_get), 'install', '-y', 'libreoffice'],
                    lambda: self.office_path,
                )
            return

        try:
            if webbrowser.open(LIBREOFFICE_DOWNLOAD):
                return
        except (OSError, webbrowser.Error):
            pass
        messagebox.showerror(
            'Could not open LibreOffice download',
            f'Open {LIBREOFFICE_DOWNLOAD} in your browser to install LibreOffice.',
            parent=self.root,
        )

    def install_f3d(self):
        if self.install_name is not None:
            return
        if find_spec('pip') is not None:
            command = [
                sys.executable,
                '-m',
                'pip',
                'install',
                '--no-input',
                F3D_REQUIREMENT,
            ]
        elif uv := shutil.which('uv'):
            command = [
                uv,
                'pip',
                'install',
                '--python',
                sys.executable,
                F3D_REQUIREMENT,
            ]
        else:
            messagebox.showerror(
                'Could not install F3D',
                'This Python environment needs pip or uv to install F3D.',
                parent=self.root,
            )
            return
        if not messagebox.askyesno(
            'Install F3D',
            f'Download {F3D_REQUIREMENT} and install it in this Python environment?\n\n'
            f'{sys.executable}',
            parent=self.root,
            default=messagebox.NO,
        ):
            return
        self.start_installation('F3D', command, lambda: self.model_path)

    def start_installation(self, name, command, current_path):
        log = None
        try:
            log = tempfile.TemporaryFile()
            process = subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
            )
        except OSError as error:
            if log is not None:
                log.close()
            messagebox.showerror(
                f'Could not install {name}', str(error), parent=self.root
            )
            return
        self.install_name = name
        self.update_install_buttons()

        def poll():
            code = process.poll()
            if code is None:
                self.root.after(200, poll)
                return
            self.install_name = None
            self.update_install_buttons()
            with log:
                if code != 0:
                    size = log.seek(0, io.SEEK_END)
                    log.seek(max(0, size - 2048))
                    detail = log.read().decode('utf-8', errors='replace').strip()
                    messagebox.showerror(
                        f'Could not install {name}',
                        detail or f'Installer exited with status {code}.',
                        parent=self.root,
                    )
                    return
            path = current_path()
            if path is not None:
                self.show(path)

        self.root.after(200, poll)

    def can_close(self):
        if self.install_name is None:
            return True
        messagebox.showinfo(
            f'Installing {self.install_name}',
            'Wait for the installation to finish before closing the app.',
            parent=self.root,
        )
        return False

    def show_fbx(self, p):
        # Read metadata and geometry object names without executing or importing the model.
        with p.open('rb') as f:
            data = f.read(8_000_000)
        if data.startswith(b'Kaydara FBX Binary'):
            version = struct.unpack_from('<I', data, 23)[0]
            lines = [
                f'Binary FBX version: {version}',
                'Object and section names (first 8 MB):',
            ]
            # FBX binary node headers use 32-bit or 64-bit offsets depending on version.
            fmt = '<QQQB' if version >= 7500 else '<IIIB'
            width = struct.calcsize(fmt)
            stack = [(27, len(data), 0)]
            while stack and len(lines) < 3000:
                pos, end, depth = stack.pop()
                if pos + width > min(end, len(data)) or depth > 40:
                    continue
                offset, count, plen, nlen = struct.unpack_from(fmt, data, pos)
                if not offset or offset <= pos or pos + width + nlen > len(data):
                    continue
                start = pos + width + nlen
                name = data[pos + width : start].decode('utf-8', 'replace')
                desc = []
                q = start
                for _ in range(min(count, 8)):
                    if q >= len(data):
                        break
                    typ = data[q : q + 1]
                    q += 1
                    if typ in (b'S', b'R') and q + 4 <= len(data):
                        n = struct.unpack_from('<I', data, q)[0]
                        q += 4
                        if typ == b'S':
                            desc.append(
                                data[q : min(q + n, q + 250)]
                                .decode('utf-8', 'replace')
                                .replace('\x00', ' ')
                            )
                        q += n
                    elif typ in {b'Y', b'C', b'I', b'F', b'D', b'L'}:
                        q += {b'Y': 2, b'C': 1, b'I': 4, b'F': 4, b'D': 8, b'L': 8}[typ]
                    else:
                        break
                lines.append(
                    '  ' * depth + name + (' : ' + ', '.join(desc) if desc else '')
                )
                if offset < end:
                    stack.append((offset, end, depth))
                child = start + plen
                if child + width < min(offset, len(data)):
                    stack.append((child, offset, depth + 1))
            self.text('\n'.join(lines) + '\n\n[Metadata preview only; no 3D rendering]')
        else:
            self.text(
                'ASCII FBX source preview (no 3D rendering)\n\n'
                + data[: self.settings.limits.text_bytes].decode(
                    'utf-8', errors='replace'
                )
            )
