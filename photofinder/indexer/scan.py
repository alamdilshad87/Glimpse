"""Find new / changed / missing files for one source folder."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from .. import config, safe_fs
from ..drives import find_letter


@dataclass
class ScanResult:
    seen: int = 0
    new: int = 0
    changed: int = 0
    missing: int = 0
    skipped: int = 0
    letter: str | None = None


def source_path(src) -> Path | None:
    letter = find_letter(src["volume_serial"], src["last_letter"])
    if not letter:
        return None
    return Path(letter + "\\") / src["root_rel"]


def requeue_misskipped(con) -> int:
    """Phone JPEGs (MPO format) were wrongly skipped as 'animated image' by v1-v5.
    JPEGs can never be animated, so put them back in the queue. A no-op once fixed."""
    n = con.execute(
        "UPDATE photos SET status='pending', skip_reason=NULL WHERE status='skipped'"
        " AND skip_reason='animated image' AND (lower(rel_path) LIKE '%.jpg' OR lower(rel_path) LIKE '%.jpeg')"
    ).rowcount
    con.commit()
    return n


def scan_source(con, src, progress=None) -> ScanResult:
    res = ScanResult()
    root = source_path(src)
    if root is None or not root.exists():
        return res
    res.letter = root.drive
    drive_root = Path(root.anchor)
    con.execute("UPDATE drives SET last_letter=? WHERE id=?", (root.drive, src["drive_id"]))

    prefix = src["root_rel"].rstrip("\\")
    like = (prefix + "\\%") if prefix else "%"
    existing = {
        r["rel_path"]: r
        for r in con.execute(
            "SELECT id, rel_path, size_bytes, mtime, status, faces_done FROM photos"
            " WHERE drive_id=? AND rel_path LIKE ?", (src["drive_id"], like)
        )
    }

    files = list(safe_fs.walk_photos(root))
    # RAW + JPEG with the same name in the same folder -> index the JPEG only
    jpeg_stems = {
        (str(f.path.parent).lower(), f.path.stem.lower())
        for f in files if f.path.suffix.lower() in (".jpg", ".jpeg", ".heic", ".heif")
    }
    seen = set()
    for f in files:
        res.seen += 1
        rel = str(f.path.relative_to(drive_root))
        seen.add(rel)
        ext = f.path.suffix.lower()
        skip = None
        if f.size < config.MIN_FILE_BYTES:
            skip = "too small file"
        elif ext in config.RAW_EXTS and (str(f.path.parent).lower(), f.path.stem.lower()) in jpeg_stems:
            skip = "RAW with JPEG twin"
        row = existing.get(rel)
        if row is None:
            con.execute(
                "INSERT INTO photos(drive_id, rel_path, size_bytes, mtime, status, skip_reason)"
                " VALUES (?,?,?,?,?,?)",
                (src["drive_id"], rel, f.size, f.mtime, "skipped" if skip else "pending", skip),
            )
            res.new += 1
            res.skipped += bool(skip)
        elif row["size_bytes"] != f.size or abs((row["mtime"] or 0) - f.mtime) > 2:
            con.execute("DELETE FROM faces WHERE photo_id=?", (row["id"],))
            con.execute("DELETE FROM image_embeddings WHERE photo_id=?", (row["id"],))
            con.execute(
                "UPDATE photos SET size_bytes=?, mtime=?, status=?, skip_reason=?, faces_done=0, n_faces=0,"
                " place_done=0, text_done=0"
                " WHERE id=?",
                (f.size, f.mtime, "skipped" if skip else "pending", skip, row["id"]),
            )
            res.changed += 1
        elif row["status"] == "missing":
            con.execute(
                "UPDATE photos SET status=? WHERE id=?",
                ("done" if row["faces_done"] else "pending", row["id"]),
            )
        if progress and res.seen % 500 == 0:
            progress(res.seen)
    for rel, row in existing.items():
        if rel not in seen and row["status"] != "missing":
            con.execute("UPDATE photos SET status='missing' WHERE id=?", (row["id"],))
            res.missing += 1
    con.commit()
    return res
