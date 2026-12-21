"""Drive identity by volume serial number, so drive letters can change freely."""
from __future__ import annotations

import ctypes
import string
import time
from pathlib import Path

# never show "insert a disk" popups when probing empty card readers
try:
    ctypes.windll.kernel32.SetErrorMode(0x0001 | 0x8000)
except Exception:  # pragma: no cover
    pass


def volume_info(path: str | Path) -> tuple[str, str]:
    """Return (serial 'XXXX-XXXX', label) of the volume holding path."""
    p = Path(path).resolve()
    root = p.anchor  # e.g. 'G:\\'
    serial = ctypes.c_uint32()
    label = ctypes.create_unicode_buffer(261)
    fs = ctypes.create_unicode_buffer(261)
    ok = ctypes.windll.kernel32.GetVolumeInformationW(
        ctypes.c_wchar_p(root), label, 261, ctypes.byref(serial), None, None, fs, 261
    )
    if not ok:
        raise OSError(f"Cannot read volume info for {root}")
    s = serial.value
    return f"{s >> 16:04X}-{s & 0xFFFF:04X}", label.value


def split_root(path: str | Path) -> tuple[str, str]:
    """'G:\\Photos\\2019' -> ('G:', 'Photos\\2019')"""
    p = Path(path).resolve()
    letter = p.drive  # 'G:'
    rel = str(p)[len(p.anchor):]
    return letter, rel


_cache: dict[str, tuple[float, str | None]] = {}


def find_letter(serial: str, hint: str | None = None, max_age: float = 30.0) -> str | None:
    """Find the current drive letter of the volume with this serial (cached ~30 s)."""
    now = time.time()
    c = _cache.get(serial)
    if c and now - c[0] < max_age:
        return c[1]
    letters = [hint.rstrip(":\\")] if hint else []
    letters += [l for l in string.ascii_uppercase if l not in letters]
    found = None
    bitmask = ctypes.windll.kernel32.GetLogicalDrives()
    for l in letters:
        if not l or not (bitmask >> (ord(l) - 65)) & 1:
            continue
        try:
            if volume_info(f"{l}:\\")[0] == serial:
                found = f"{l}:"
                break
        except OSError:
            continue
    _cache[serial] = (now, found)
    return found
