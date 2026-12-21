"""The ONLY module that touches photo sources. It has read functions only.

There is deliberately no write / delete / move / rename function here. Files are
opened in "rb" mode only. Copying goes *from* a source *to* a destination that is
checked to be outside every registered source (see export.py).
"""
from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

from . import config


@dataclass(frozen=True)
class FileInfo:
    path: Path
    size: int
    mtime: float


def walk_photos(root: Path) -> Iterator[FileInfo]:
    """Yield photo files under root in stable folder order (HDD friendly)."""
    stack = [Path(root)]
    while stack:
        d = stack.pop()
        try:
            with os.scandir(d) as it:
                entries = sorted(it, key=lambda e: e.name.lower())
        except (PermissionError, FileNotFoundError, OSError):
            continue
        subdirs = []
        for e in entries:
            name_l = e.name.lower()
            try:
                if e.is_dir(follow_symlinks=False):
                    if name_l in config.SKIP_DIRS or name_l.startswith("."):
                        continue
                    subdirs.append(Path(e.path))
                elif e.is_file(follow_symlinks=False):
                    if os.path.splitext(name_l)[1] in config.ALL_EXTS:
                        st = e.stat()
                        yield FileInfo(Path(e.path), st.st_size, st.st_mtime)
            except OSError:
                continue
        stack.extend(reversed(subdirs))


def read_bytes(path: Path) -> bytes:
    with open(path, "rb") as f:
        return f.read()


def quick_hash(data: bytes) -> str:
    h = hashlib.sha1()
    h.update(str(len(data)).encode())
    h.update(data[:65536])
    h.update(data[-65536:])
    return h.hexdigest()


def exists(path: Path) -> bool:
    return Path(path).exists()


def copy_from(src: Path, dst: Path) -> None:
    """Copy src (a photo) to dst. dst must not exist; caller has checked dst is safe."""
    import shutil

    if Path(dst).exists():
        raise FileExistsError(dst)
    # open dst with "xb": fails if the file appeared meanwhile -> never overwrites
    with open(src, "rb") as fsrc, open(dst, "xb") as fdst:
        shutil.copyfileobj(fsrc, fdst, 1024 * 1024)
    shutil.copystat(src, dst)
