"""Reader thread -> decode workers -> face AI -> batched DB writer. Resumable.

A photo is marked 'done' only when its faces are committed. Stopping at any time
loses at most the current unfinished batch, which is redone next run.
"""
from __future__ import annotations

import json
import queue
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

from .. import config, db, imaging, safe_fs
from ..models.faces import get_model
from .scan import source_path

_STOP = object()


class Journal:
    """Append-only crash journal: 'S id' when work on a photo starts, 'E id' when it
    ends. Written unbuffered, so after a hard crash (the whole process dies) the
    photos that were mid-way are known and can be retried one by one."""

    def __init__(self, path: Path | None):
        self.fd = None
        if path is not None:
            import os
            self._os = os
            self.fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_BINARY)
        self._lock = threading.Lock()

    def mark(self, tag: str, pid: int) -> None:
        if self.fd is not None:
            with self._lock:
                self._os.write(self.fd, f"{tag} {pid}\n".encode())

    def close(self) -> None:
        if self.fd is not None:
            self._os.close(self.fd)
            self.fd = None


def unfinished(path: Path) -> list[int]:
    """Photo ids that were started but not finished when the journal stopped."""
    open_ids: dict[int, None] = {}
    try:
        for line in path.read_text(encoding="ascii", errors="ignore").splitlines():
            parts = line.split()
            if len(parts) != 2 or not parts[1].isdigit():
                continue
            if parts[0] == "S":
                open_ids[int(parts[1])] = None
            elif parts[0] == "E":
                open_ids.pop(int(parts[1]), None)
    except FileNotFoundError:
        return []
    return list(open_ids)

_journal = Journal(None)
_CRASH_TEST = __import__("os").environ.get("PHOTOFINDER_TEST_CRASH", "")


def thumb_rel(photo_id: int) -> str:
    return f"{photo_id % 256:02x}/{(photo_id // 256) % 256:02x}/{photo_id}.webp"


def _reader(rows, drive_letters, q: queue.Queue, stop: threading.Event):
    """Read files one at a time in folder order (smooth for HDDs)."""
    for r in rows:
        if stop.is_set():
            break
        letter = drive_letters.get(r["drive_id"])
        path = Path(letter + "\\") / r["rel_path"]
        try:
            data = safe_fs.read_bytes(path)
            q.put((r, path, data, None))
        except Exception as e:  # unreadable / unplugged
            q.put((r, path, None, f"read error: {e}"))
    q.put(_STOP)


def _decode(item):
    r, path, data, err = item
    _journal.mark("S", r["id"])
    if _CRASH_TEST and _CRASH_TEST in path.name:  # test hook: simulate a hard native crash
        import ctypes
        ctypes.windll.kernel32.RaiseFailFastException(None, None, 0)
    if err:
        return r, None, None, ("error", err)
    try:
        dec = imaging.decode(data, path.suffix, file_mtime=r["mtime"])
        return r, dec, safe_fs.quick_hash(data), None
    except imaging.SkipImage as e:
        return r, None, None, ("skipped", str(e))
    except Exception as e:
        return r, None, None, ("error", f"{type(e).__name__}: {e}"[:300])


def run_faces(con, limit: int | None = None, progress=None, stop: threading.Event | None = None,
              only_ids: list[int] | None = None, careful: bool = False,
              journal_path: Path | None = None) -> dict:
    """Process all pending photos on connected drives. Returns run stats.

    careful=True handles one photo at a time and saves after each, so a photo that
    crashes the whole program can be pinned down exactly (used after a crash)."""
    global _journal
    config.ensure_dirs()
    stop = stop or threading.Event()
    sources = db.list_sources(con)
    letters = {}
    for s in sources:
        p = source_path(s)
        if p is not None:
            letters[s["drive_id"]] = p.drive
    if not letters:
        return {"processed": 0, "note": "no photo drive connected"}
    ph = ",".join("?" * len(letters))
    sql = (f"SELECT id, drive_id, rel_path, mtime FROM photos WHERE status='pending'"
           f" AND drive_id IN ({ph}) ORDER BY drive_id, rel_path")
    rows = con.execute(sql, list(letters)).fetchall()
    if only_ids is not None:
        want = set(only_ids)
        rows = [r for r in rows if r["id"] in want]
    if limit:
        rows = rows[:limit]
    total = len(rows)
    stats = {"total": total, "processed": 0, "done": 0, "skipped": 0, "errors": 0,
             "faces": 0, "seconds_ai": 0.0, "seconds": 0.0}
    if not total:
        return stats

    model = get_model()
    run_id = con.execute(
        "INSERT INTO index_runs(started_at, settings) VALUES (?,?)",
        (time.time(), json.dumps({"step": "faces", "det_min": config.DET_SCORE_MIN,
                                  "face_min_px": config.FACE_MIN_PX, "threads": config.ORT_THREADS})),
    ).lastrowid
    con.commit()

    workers, ahead, batch_size = (1, 1, 1) if careful else (config.DECODE_WORKERS, config.QUEUE_SIZE, config.BATCH_SIZE)
    _journal = Journal(journal_path)
    q_in: queue.Queue = queue.Queue(maxsize=ahead)
    reader_stop = threading.Event()  # our own signal: `stop` belongs to the caller, who may run more steps
    reader = threading.Thread(target=_reader, args=(rows, letters, q_in, reader_stop), daemon=True)
    reader.start()
    pool = ThreadPoolExecutor(max_workers=workers)
    pending_futs: list = []
    batch: list = []
    t0 = time.time()

    def items():
        while True:
            it = q_in.get()
            if it is _STOP:
                return
            yield it

    src = items()
    exhausted = False

    def fill():
        nonlocal exhausted
        while not exhausted and len(pending_futs) < ahead:
            try:
                pending_futs.append(pool.submit(_decode, next(src)))
            except StopIteration:
                exhausted = True

    try:
        fill()
        while pending_futs:
            if stop.is_set():
                break
            fut = pending_futs.pop(0)
            if not careful:
                fill()  # decode the next photos while this one is analysed
            r, dec, qh, fail = fut.result()
            if fail:
                batch.append(("fail", r, fail))
            else:
                ta = time.time()
                faces = model.analyze(dec.rgb, min_score=config.DET_SCORE_MIN,
                                      min_px=config.FACE_MIN_PX * dec.scale)
                stats["seconds_ai"] += time.time() - ta
                stats["faces"] += len(faces)
                batch.append(("ok", r, (dec, qh, faces)))
            stats["processed"] += 1
            if len(batch) >= batch_size:
                _write(con, batch, stats)
                for _, done_r, _ in batch:
                    _journal.mark("E", done_r["id"])
                batch = []
            if progress:
                progress(stats, time.time() - t0)
            if careful:
                fill()  # strictly one photo at a time
    finally:
        reader_stop.set()
        if batch:
            _write(con, batch, stats)
            for _, done_r, _ in batch:
                _journal.mark("E", done_r["id"])
        _journal.close()
        pool.shutdown(wait=False, cancel_futures=True)
        stats["seconds"] = time.time() - t0
        con.execute(
            "UPDATE index_runs SET finished_at=?, processed=?, errors=?, skipped=?, seconds_ai=? WHERE id=?",
            (time.time(), stats["processed"], stats["errors"], stats["skipped"], stats["seconds_ai"], run_id),
        )
        con.commit()
    return stats


def _write(con, batch, stats):
    files: list[tuple[Path, bytes]] = []
    with con:
        for kind, r, payload in batch:
            pid = r["id"]
            if kind == "fail":
                status, reason = payload
                con.execute("UPDATE photos SET status=?, skip_reason=? WHERE id=?", (status, reason, pid))
                stats["skipped" if status == "skipped" else "errors"] += 1
                continue
            dec, qh, faces = payload
            con.execute("DELETE FROM faces WHERE photo_id=?", (pid,))
            for f in faces:
                box = f.box / dec.scale  # back to original-image pixels
                kps = (f.kps / dec.scale).astype(np.float32)
                fid = con.execute(
                    "INSERT INTO faces(photo_id, x1, y1, x2, y2, landmarks, det_score, face_size, emb)"
                    " VALUES (?,?,?,?,?,?,?,?,?)",
                    (pid, *map(float, box), kps.tobytes(), f.score, float(box[2] - box[0]), db.emb_to_blob(f.emb)),
                ).lastrowid
                files.append((config.FACETHUMBS_DIR / f"{fid}.webp", imaging.to_webp(f.crop, config.FACETHUMB_SIDE)))
            tr = thumb_rel(pid)
            files.append((config.THUMBS_DIR / tr, dec.thumb_webp))
            con.execute(
                "UPDATE photos SET status='done', skip_reason=NULL, faces_done=1, n_faces=?, quick_hash=?,"
                " width=?, height=?, taken_at=?, gps_lat=?, gps_lon=?, camera=?, thumb_path=? WHERE id=?",
                (len(faces), qh, dec.width, dec.height, dec.taken_at, dec.gps_lat, dec.gps_lon,
                 dec.camera, tr, pid),
            )
            stats["done"] += 1
        # thumbnails are written inside the transaction window; if we crash before
        # commit they are simply overwritten on the next run
        for p, b in files:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b)
