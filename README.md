# File Sorter / Duplicate finder
A quick and simple way to sort your files!


Run `python main.py "/path/to/folder/to/sort"` to open a folder, or run `python main.py` to choose a folder in the startup dialog. You can then sort your files (with a preview of its content) with the shortcuts: (K)eep, (R)ename, (U)ncertain, (D)elete.

Files are not deleted, but moved in a folder (default: `/path/to/folder/to/sort/_reviewed_files/`). You can permanently delete this folder when you are completely sure that you sorted your files. "Kept" and "Uncertain" files are listed in the folder, but only as symbolic links. So this application, by itself, does not save you space on your computer (it actually adds a little bit of data for conserving history).

## Quickstart

Use Python 3.10 or newer. Tested on Ubuntu 26.04 LTS with Python 3.12.

If using *uv*:
```sh
uv venv .venv
source .venv/bin/activate
uv pip install -r requirements.txt
```
Otherwise:
```sh
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -r requirements.txt
```

Now, simply run
```sh
python3 main.py
```

## Dependencies

### Required

- Python>=3.10
- Pillow>=10
- PyMuPDF>=1.24.3
- py7zr>=0.22
- rarfile>=4.2
- defusedxml
- tomli>=2
- Tkinter with Tcl/Tk support

### Optional

- [LibreOffice](https://www.libreoffice.org/) allows full Office document previews by converting them to PDF. `sudo apt install libreoffice` or use the "Install LibreOffice" button in the application when it may be needed.
- [F3D](https://f3d.app/) Python bindings allows STL and FBX renders. `pip install f3d>=4` or use the "Install F3D" button.

## Configure previews

You can change the file [`preview_config.toml`](preview_config.toml) to modify how files are previewed.

For example, this profile disables FBX previews and LibreOffice conversion and limits text previews to 64 KiB.

```toml
office_conversion = false

[preview_overrides]
fbx = "none"

[limits]
text_bytes = 65_536
```

- `preview_overrides` assigns a preview to individual extensions regardless of their group. Use `none` to turn preview off for an extension or a whole group. Preview types are `auto`, `none`, `hex`, `image`, `archive`, `pdf`, `office`, `text`, `sqlite`, `font`, `xml`, `3d`, and `fbx` (metadata).
- `default_preview` applies when an extension has neither a group nor an override. The default, `auto`, tries image and text previews before showing hexadecimal bytes.
- `office_conversion` controls full Office previews through LibreOffice. Embedded thumbnails and archive listings remain available where supported.
- `limits` controls text bytes, archive entries and nodes, XML nodes, and image pixel counts. Use `0` for either app's image pixel limit to leave that app's limit unset.

A separate config inherits omitted settings and individual limit values. If it supplies `groups` or `preview_overrides`, that section replaces the corresponding default section in full. Restart the GUI to apply changes.

Warning: Only a small amount of extensions are proposed here. I just filled it for my personal use and maybe it will be continued in the future...

## 3D previews

The default 3D models group renders STL and FBX files as still images. If F3D is missing, select "Install F3D" in the preview and confirm. The app installs the optional Python bindings in the current environment using pip or uv, then retries the open 3D preview. You can also install the bindings from a terminal.

```sh
python -m pip install "f3d>=4"
```

FBX rendering uses F3D's Assimp plugin, included in the official Python wheel. If rendering fails, the pane shows the error and displays FBX metadata when available.

# Is that useful?

This project was started because I manage to run very successfully a `rm -rf ~/*` command one day (yep yep yep...) and [PhotoRec](https://photorec.net/) was a very useful tool to retrieve many lost documents, but the file names are not correct, so I needed to easily sort the useful from wasteful documents. Anyway, this may help someone one day :)

<a href="https://www.buymeacoffee.com/marchartley" target="_blank"><img src="https://cdn.buymeacoffee.com/buttons/v2/default-yellow.png" alt="Buy Me a Coffee" style="height: 60px !important;width: 217px !important;" ></a>