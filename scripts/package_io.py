"""Bound the raw input snapshot used for package hashing and loading."""
import os
import stat
from pathlib import Path

MAX_FILE_BYTES = 32 * 1024 * 1024
MAX_PACKAGE_BYTES = 128 * 1024 * 1024
MAX_PACKAGE_FILES = 256
MAX_PACKAGE_ENTRIES = 1024
MAX_DIRECTORY_DEPTH = 16


def read_package_files(package_dir):
    root = Path(package_dir)
    if root.is_symlink():
        raise ValueError('package symlinks are unsupported')
    if not root.exists():
        return {}
    if not root.is_dir():
        raise ValueError('package path must be a directory')
    files, pending = {}, [(root, 0)]
    total_bytes = entries_seen = 0
    while pending:
        directory, depth = pending.pop()
        with os.scandir(directory) as entries:
            for entry in entries:
                entries_seen += 1
                if entries_seen > MAX_PACKAGE_ENTRIES:
                    raise ValueError('package resource limit exceeded: directory entries')
                path = Path(entry.path)
                rel = path.relative_to(root).as_posix()
                mode = entry.stat(follow_symlinks=False).st_mode
                if stat.S_ISLNK(mode):
                    raise ValueError('package symlinks are unsupported: ' + rel)
                if stat.S_ISDIR(mode):
                    if depth + 1 > MAX_DIRECTORY_DEPTH:
                        raise ValueError('package resource limit exceeded: directory depth')
                    pending.append((path, depth + 1))
                    continue
                if not stat.S_ISREG(mode):
                    raise ValueError('package requires regular files: ' + rel)
                if len(files) == MAX_PACKAGE_FILES:
                    raise ValueError('package resource limit exceeded: file count')
                remaining = MAX_PACKAGE_BYTES - total_bytes
                # O_NONBLOCK avoids hanging if a file is replaced by a FIFO;
                # O_NOFOLLOW rejects a final-component symlink substitution.
                flags = os.O_RDONLY | getattr(os, 'O_NONBLOCK', 0) | getattr(os, 'O_NOFOLLOW', 0)
                descriptor = os.open(path, flags)
                with os.fdopen(descriptor, 'rb') as stream:
                    info = os.fstat(stream.fileno())
                    if not stat.S_ISREG(info.st_mode):
                        raise ValueError('package requires regular files: ' + rel)
                    if info.st_size > MAX_FILE_BYTES:
                        raise ValueError('package resource limit exceeded: file bytes: ' + rel)
                    if info.st_size > remaining:
                        raise ValueError('package resource limit exceeded: total bytes')
                    data = stream.read(min(MAX_FILE_BYTES, remaining) + 1)
                # Check actual bytes too, in case a file grew after fstat.
                if len(data) > MAX_FILE_BYTES:
                    raise ValueError('package resource limit exceeded: file bytes: ' + rel)
                if len(data) > remaining:
                    raise ValueError('package resource limit exceeded: total bytes')
                total_bytes += len(data)
                files[rel] = data
    return files
