"""Path selection and directory traversal shared by the file tools."""

import os
from pathlib import Path


def unique_path(path, *, reserved=(), start=1):
    """Choose an unoccupied path, including names reserved by a dry run."""
    candidate = path
    counter = start
    while candidate in reserved or os.path.lexists(candidate):
        candidate = path.with_name(f"{path.stem}_{counter}{path.suffix}")
        counter += 1
    return candidate


def rename_without_overwriting(source, destination):
    """Rename a file after exclusively reserving its new name."""
    if source == destination:
        # Windows paths compare equal for case-only changes.
        source.rename(destination)
        return
    destination.touch(exist_ok=False)
    try:
        source.replace(destination)
    except OSError:
        destination.unlink()
        raise


def walk_files(
    root,
    *,
    skip_directory,
    recursive=True,
    skip_junctions=False,
    on_error=None,
    check_cancel=None,
):
    """Yield non-symlink file entries for callers to validate."""
    is_junction = getattr(os.path, "isjunction", lambda path: False)
    for base, directories, filenames in os.walk(
        root, followlinks=False, onerror=on_error
    ):
        if check_cancel is not None:
            check_cancel()
        folder = Path(base)
        directories[:] = (
            [
                name
                for name in directories
                if not skip_directory(folder / name)
                and not (folder / name).is_symlink()
                and not (skip_junctions and is_junction(folder / name))
            ]
            if recursive
            else []
        )
        for name in filenames:
            if check_cancel is not None:
                check_cancel()
            path = folder / name
            if not path.is_symlink():
                yield path
