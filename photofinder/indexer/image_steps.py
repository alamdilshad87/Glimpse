"""Place (DINOv2) and text (CLIP) steps. They read the thumbnails already saved in
data/thumbs (made by the face step), so they never touch the photo drive and work
with it unplugged. Resumable: a photo's flag is set only when its fingerprint is saved.
"""
from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np
from PIL import Image

from .. import config, db

STEPS = {"place": "place_done", "text": "text_done"}


def _load_thumb(rel: str):
    try:
        with Image.open(config.THUMBS_DIR / rel) as im:
            return np.asarray(im.convert("RGB"))
    except Exception:
        return None


def _model(kind):
    if kind == "place":
        from ..models import place
        m = place.get_model()
        return m.embed, m.runner.name, place.MODEL_VERSION
    from ..models import text
    m = text.get_model()
    return m.embed_images, m.vision.name, text.MODEL_VERSION


def models_present(kind: str) -> bool:
    if kind == "place":
        return config.PLACE_MODEL.exists()
    return all(p.exists() for p in (config.CLIP_VISION_MODEL, config.CLIP_TEXT_MODEL, config.CLIP_TOKENIZER))


def run_image_step(con, kind: str, limit: int | None = None, progress=None,
                   stop: threading.Event | None = None, batch: int = 32, commit_every: int = 256) -> dict:
    flag = STEPS[kind]
    stop = stop or threading.Event()
    rows = con.execute(
        f"SELECT id, thumb_path FROM photos WHERE status='done' AND {flag}=0 AND thumb_path IS NOT NULL"
        f" AND thumb_path != '' ORDER BY id").fetchall()
    if limit:
        rows = rows[:limit]
    stats = {"total": len(rows), "processed": 0, "done": 0, "errors": 0, "seconds": 0.0, "engine": None}
    if not rows:
        return stats
    embed, engine, version = _model(kind)
    stats["engine"] = engine
    t0 = time.time()
    pool = ThreadPoolExecutor(max_workers=config.DECODE_WORKERS)
    pending = []
    try:
        chunks = [rows[i:i + batch] for i in range(0, len(rows), batch)]
        futs = [pool.submit(lambda c: [_load_thumb(r["thumb_path"]) for r in c], chunks[0])]
        for ci, chunk in enumerate(chunks):
            if stop.is_set():
                break
            imgs = futs[ci].result()
            if ci + 1 < len(chunks):
                futs.append(pool.submit(lambda c: [_load_thumb(r["thumb_path"]) for r in c], chunks[ci + 1]))
            ok = [(r, im) for r, im in zip(chunk, imgs) if im is not None]
            bad = [r for r, im in zip(chunk, imgs) if im is None]
            embs = embed([im for _, im in ok]) if ok else []
            for (r, _), e in zip(ok, embs):
                pending.append((r["id"], e))
            stats["errors"] += len(bad)
            stats["processed"] += len(chunk)
            if len(pending) >= commit_every:
                _save(con, kind, flag, version, pending)
                stats["done"] += len(pending)
                pending = []
            if progress:
                progress(stats, time.time() - t0)
    finally:
        if pending:
            _save(con, kind, flag, version, pending)
            stats["done"] += len(pending)
        pool.shutdown(wait=False, cancel_futures=True)
        stats["seconds"] = time.time() - t0
    return stats


def _save(con, kind, flag, version, items):
    with con:
        con.executemany(
            "INSERT OR REPLACE INTO image_embeddings(photo_id, kind, model_version, emb) VALUES (?,?,?,?)",
            [(pid, kind, version, db.emb_to_blob(e)) for pid, e in items])
        con.executemany(f"UPDATE photos SET {flag}=1 WHERE id=?", [(pid,) for pid, _ in items])
