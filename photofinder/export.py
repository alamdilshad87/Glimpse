"""Copy selected photos to a folder. Copy only, never overwrite, never into a photo source."""
from __future__ import annotations

from pathlib import Path

from . import db, safe_fs
from .drives import find_letter


def source_roots(con) -> list[Path]:
    roots = []
    for s in db.list_sources(con):
        letter = find_letter(s["volume_serial"], s["last_letter"])
        if letter:
            roots.append(Path(letter + "\\") / s["root_rel"])
    return roots


def _inside(child: Path, parent: Path) -> bool:
    try:
        child.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def unique_name(dest: Path) -> Path:
    if not dest.exists():
        return dest
    i = 2
    while True:
        cand = dest.with_name(f"{dest.stem} ({i}){dest.suffix}")
        if not cand.exists():
            return cand
        i += 1


def copy_photos(con, photo_ids: list[int], dest_dir: str, keep_structure: bool = False) -> dict:
    dest_root = Path(dest_dir).expanduser()
    if not dest_root.is_absolute():
        raise ValueError("Please choose a full folder path, e.g. D:\\Exports\\Trip")
    for root in source_roots(con):
        if _inside(dest_root, root):
            raise ValueError(f"Refusing to copy into a photo source ({root}). Choose another folder.")
    dest_root.mkdir(parents=True, exist_ok=True)
    report = {"copied": [], "failed": [], "dest": str(dest_root)}
    ph = ",".join("?" * len(photo_ids)) or "NULL"
    rows = con.execute(
        f"SELECT p.id, p.rel_path, p.size_bytes, d.volume_serial, d.last_letter FROM photos p"
        f" JOIN drives d ON d.id=p.drive_id WHERE p.id IN ({ph})", photo_ids
    ).fetchall()
    for r in rows:
        letter = find_letter(r["volume_serial"], r["last_letter"])
        if not letter:
            report["failed"].append({"id": r["id"], "error": "photo drive not connected"})
            continue
        src = Path(letter + "\\") / r["rel_path"]
        sub = Path(r["rel_path"]).parent if keep_structure else Path()
        target_dir = dest_root / sub
        try:
            target_dir.mkdir(parents=True, exist_ok=True)
            dst = unique_name(target_dir / src.name)
            safe_fs.copy_from(src, dst)
            if dst.stat().st_size != src.stat().st_size:
                raise IOError("size check failed after copy")
            report["copied"].append({"id": r["id"], "to": str(dst)})
        except Exception as e:
            report["failed"].append({"id": r["id"], "error": str(e)})
    return report
