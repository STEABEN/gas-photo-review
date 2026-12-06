"""Archive completed photo uploads on a Linux server."""

import argparse
from datetime import date
import errno
import logging
import os
from pathlib import Path
import stat
import time


PHOTO_SUFFIXES = {".jpg", ".jpeg", ".png", ".heic", ".webp", ".bmp", ".tif", ".tiff"}


def fingerprint(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def sync_directory(path):
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def ensure_directory(path, root):
    if path == root:
        return
    ensure_directory(path.parent, root)
    path.mkdir(exist_ok=True)
    if path.is_symlink() or not path.is_dir():
        raise OSError(f"Invalid archive directory: {path}")
    sync_directory(path.parent)


def archive_file(source, target, root, cutoff, dry_run):
    info = source.lstat()
    if not stat.S_ISREG(info.st_mode) or max(info.st_mtime, info.st_ctime) > cutoff:
        return False
    if dry_run:
        logging.info("Eligible: %s -> %s", source, target)
        return True

    ensure_directory(target.parent, root)
    descriptor = os.open(source, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        if fingerprint(os.fstat(descriptor)) != fingerprint(info):
            return False
        os.fsync(descriptor)
        index = 0
        while True:
            candidate = target if index == 0 else target.with_name(
                f"{target.stem}_{index}{target.suffix}"
            )
            try:
                os.link(source, candidate, follow_symlinks=False)
                break
            except FileExistsError:
                existing = candidate.lstat()
                if fingerprint(existing) == fingerprint(info):
                    break
                index += 1

        sync_directory(candidate.parent)
        if (fingerprint(candidate.lstat()) != fingerprint(info)
                or fingerprint(source.lstat()) != fingerprint(info)):
            logging.error("File changed during archival: %s", source)
            return False
        source.unlink()
        sync_directory(source.parent)
    finally:
        os.close(descriptor)
    logging.info("Archived: %s -> %s", source, candidate)
    return True


def scan(inbox, root, day, cutoff, dry_run):
    failures = 0
    archived = 0
    cleaned_dirs = set()

    def walk_error(error):
        nonlocal failures
        failures += 1
        logging.error("Cannot scan upload directory: %s", error)

    for directory, subdirs, names in os.walk(inbox, onerror=walk_error):
        subdirs[:] = sorted(name for name in subdirs if not name.startswith("."))
        for name in sorted(names):
            source = Path(directory) / name
            if name.startswith(".") or source.suffix.lower() not in PHOTO_SUFFIXES:
                continue
            try:
                target = root / day.isoformat() / source.relative_to(inbox)
                if archive_file(source, target, root, cutoff, dry_run):
                    archived += 1
                    cleaned_dirs.update(parent for parent in source.parents if inbox in parent.parents)
            except OSError:
                failures += 1
                logging.exception("Cannot archive: %s", source)
    if not dry_run:
        for directory in sorted(cleaned_dirs, key=lambda path: -len(path.parts)):
            try:
                directory.rmdir()
            except OSError as error:
                if error.errno not in (errno.ENOTEMPTY, errno.EEXIST, errno.ENOENT):
                    failures += 1
                    logging.error("Cannot remove empty directory: %s", error)
    logging.info("Photos %s: %d. Errors: %d", "eligible" if dry_run else "archived", archived, failures)
    return int(failures > 0)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inbox", required=True, type=Path)
    parser.add_argument("--archive", required=True, type=Path)
    parser.add_argument("--date", type=date.fromisoformat, help="Override server-local archive date")
    parser.add_argument("--min-age", type=int, default=600, help="Minimum file age in seconds")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if args.min_age < 0:
        parser.error("--min-age must be nonnegative")
    inbox, root = args.inbox.resolve(), args.archive.resolve()
    if inbox == root or inbox in root.parents or root in inbox.parents:
        parser.error("Upload and archive directories must be separate")
    if not inbox.is_dir() or not root.is_dir():
        parser.error("Create both directories before running")
    if inbox.stat().st_dev != root.stat().st_dev:
        parser.error("Both directories must be on the same filesystem")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    day, cutoff = args.date or date.today(), time.time() - args.min_age
    if args.dry_run:
        return scan(inbox, root, day, cutoff, True)

    import fcntl
    with (root / ".archive.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            logging.info("Another archive run is active")
            return 0
        return scan(inbox, root, day, cutoff, False)


if __name__ == "__main__":
    raise SystemExit(main())
