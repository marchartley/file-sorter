#!/usr/bin/env python3

import shutil
import argparse
from pathlib import Path

from src.file_paths import unique_path, walk_files


def organize_files(source, destination, dry_run=False):
    source = Path(source).expanduser().resolve()
    destination = Path(destination).expanduser().resolve()

    if not source.is_dir():
        print(f"Error: Source folder does not exist: {source}")
        return

    if source == destination:
        print("Error: Source and destination must be different.")
        return

    moved = 0
    errors = 0

    # Recursively collect files before moving them.
    files = [
        path
        for path in walk_files(
            source, skip_directory=lambda path: path.resolve() == destination
        )
        if path.is_file()
    ]

    print(f"Source:      {source}")
    print(f"Destination: {destination}")
    print(f"Files found: {len(files)}")
    print("-" * 60)

    reserved = set()

    for file_path in files:
        extension = file_path.suffix.lower().lstrip(".")

        if not extension:
            extension = "no_extension"

        target_folder = destination / extension
        target_path = unique_path(target_folder / file_path.name, reserved=reserved)
        reserved.add(target_path)

        try:
            if dry_run:
                print(f"[DRY RUN] {file_path} -> {target_path}")
            else:
                target_folder.mkdir(parents=True, exist_ok=True)
                shutil.move(str(file_path), str(target_path))
                print(f"Moved: {file_path} -> {target_path}")

            moved += 1

        except OSError as error:
            print(f"Error moving {file_path}: {error}")
            errors += 1

    print("-" * 60)

    if dry_run:
        print(f"Files that would be moved: {moved}")
    else:
        print(f"Files successfully moved: {moved}")

    print(f"Errors: {errors}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Recursively organize files by extension."
    )

    parser.add_argument("source", help="Source directory to scan recursively")

    parser.add_argument(
        "destination",
        nargs="?",
        help="Destination directory (default: source/organized)",
    )

    parser.add_argument(
        "--dry-run", action="store_true", help="Preview changes without moving files"
    )

    args = parser.parse_args()

    destination = (
        args.destination if args.destination else Path(args.source) / "organized"
    )

    organize_files(args.source, destination, args.dry_run)
