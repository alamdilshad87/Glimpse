"""Mode C (place, DINOv2 + GPS bonus) and mode D (text, CLIP)."""
from __future__ import annotations

import threading

import numpy as np

from .. import config, db

EARTH_R = 6371000.0


class ImageIndex:
    """All whole-photo fingerprints of one kind, kept in memory."""

    def __init__(self, kind: str, center: bool = False):
        self.kind = kind
        # centring (subtract the collection's average fingerprint) spreads the scores out,
        # so "looks" and the GPS bonus are on a sensible scale
        self.center = center
        self.mean = None
        self._lock = threading.Lock()
        self.sig = None
        self.emb = np.zeros((0, 1), np.float32)
        self.photo_ids = np.zeros(0, np.int64)
        self.lat = np.zeros(0)
        self.lon = np.zeros(0)

    def refresh(self, con) -> "ImageIndex":
        with self._lock:
            r = con.execute(
                "SELECT COUNT(*) n, COALESCE(SUM(photo_id),0) s FROM image_embeddings WHERE kind=?",
                (self.kind,)).fetchone()
            sig = (r["n"], r["s"])
            if sig == self.sig:
                return self
            rows = con.execute(
                "SELECT e.photo_id, e.emb, p.gps_lat, p.gps_lon FROM image_embeddings e"
                " JOIN photos p ON p.id=e.photo_id WHERE e.kind=? ORDER BY e.photo_id",
                (self.kind,)).fetchall()
            if rows:
                emb = np.stack([db.blob_to_emb(x["emb"]) for x in rows])
                if self.center and len(emb) >= 20:
                    self.mean = emb.mean(axis=0)
                    emb = emb - self.mean
                    emb /= np.linalg.norm(emb, axis=1, keepdims=True).clip(1e-9)
                else:
                    self.mean = None
                self.emb = emb.astype(np.float32)
            else:
                self.emb = np.zeros((0, 1), np.float32)
            self.photo_ids = np.array([x["photo_id"] for x in rows], np.int64)
            self.lat = np.array([np.nan if x["gps_lat"] is None else x["gps_lat"] for x in rows], np.float64)
            self.lon = np.array([np.nan if x["gps_lon"] is None else x["gps_lon"] for x in rows], np.float64)
            self.sig = sig
            return self

    def prepare_query(self, q: np.ndarray) -> np.ndarray:
        q = np.asarray(q, np.float32)
        if self.mean is not None:
            q = q - self.mean
            q = q / max(1e-9, float(np.linalg.norm(q)))
        return q


place_index = ImageIndex("place", center=True)
text_index = ImageIndex("text")


def distance_m(lat, lon, lats, lons) -> np.ndarray:
    p1, p2 = np.radians(lat), np.radians(lats)
    dp, dl = p2 - p1, np.radians(lons - lon)
    a = np.sin(dp / 2) ** 2 + np.cos(p1) * np.cos(p2) * np.sin(dl / 2) ** 2
    return 2 * EARTH_R * np.arcsin(np.sqrt(np.clip(a, 0, 1)))


def place_scores(index: ImageIndex, q: np.ndarray, gps: tuple[float, float] | None = None,
                 limit: int = 500, exclude: set[int] | None = None) -> list[dict]:
    """Looks (cosine) plus a GPS bonus when both photos have a location."""
    if not len(index.photo_ids):
        return []
    look = index.emb @ index.prepare_query(q)
    score = look.copy()
    dist = np.full(len(look), np.nan)
    if gps is not None:
        dist = distance_m(gps[0], gps[1], index.lat, index.lon)
        known = ~np.isnan(dist)
        score[known & (dist <= config.GPS_NEAR_M)] += config.GPS_NEAR_BONUS
        score[known & (dist > config.GPS_FAR_KM * 1000)] -= config.GPS_FAR_PENALTY
    order = np.argsort(-score)
    out = []
    for i in order:
        pid = int(index.photo_ids[i])
        if exclude and pid in exclude:
            continue
        out.append({"id": pid, "score": round(float(score[i]), 4), "look": round(float(look[i]), 4),
                    "distance_m": None if np.isnan(dist[i]) else round(float(dist[i]))})
        if len(out) >= limit:
            break
    return out


def text_scores(index: ImageIndex, q: np.ndarray, limit: int = 500) -> list[dict]:
    if not len(index.photo_ids):
        return []
    s = index.emb @ np.asarray(q, np.float32)
    order = np.argsort(-s)[:limit]
    return [{"id": int(index.photo_ids[i]), "score": round(float(s[i]), 4)} for i in order]
