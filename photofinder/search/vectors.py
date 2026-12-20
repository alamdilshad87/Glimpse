"""Face fingerprint matrix kept in memory for fast search (one matrix multiply).

The database is the source of truth; data/vectors/faces_arcface.npy is a cache so
the search page starts fast. It is rebuilt whenever the faces table changes.
"""
from __future__ import annotations

import threading

import numpy as np

from .. import config, db


class FaceIndex:
    def __init__(self):
        self._lock = threading.Lock()
        self.sig = None
        self.emb = np.zeros((0, 512), np.float32)
        self.face_ids = np.zeros(0, np.int64)
        self.photo_ids = np.zeros(0, np.int64)

    @staticmethod
    def _signature(con):
        r = con.execute("SELECT COUNT(*) n, COALESCE(MAX(id),0) m, COALESCE(SUM(id),0) s FROM faces").fetchone()
        return (r["n"], r["m"], r["s"])

    def refresh(self, con) -> "FaceIndex":
        with self._lock:
            sig = self._signature(con)
            if sig == self.sig:
                return self
            cache = config.VECTORS_DIR / "faces_arcface.npz"
            if cache.exists():
                try:
                    z = np.load(cache)
                    if tuple(z["sig"].tolist()) == sig:
                        self.emb, self.face_ids, self.photo_ids = z["emb"], z["face_ids"], z["photo_ids"]
                        self.sig = sig
                        return self
                except Exception:
                    pass
            rows = con.execute("SELECT id, photo_id, emb FROM faces ORDER BY id").fetchall()
            n = len(rows)
            emb = np.empty((n, 512), np.float32)
            fids = np.empty(n, np.int64)
            pids = np.empty(n, np.int64)
            for i, r in enumerate(rows):
                emb[i] = db.blob_to_emb(r["emb"])
                fids[i] = r["id"]
                pids[i] = r["photo_id"]
            self.emb, self.face_ids, self.photo_ids, self.sig = emb, fids, pids, sig
            try:
                config.VECTORS_DIR.mkdir(parents=True, exist_ok=True)
                np.savez(cache, emb=emb, face_ids=fids, photo_ids=pids, sig=np.array(sig, np.int64))
            except OSError:
                pass
            return self


face_index = FaceIndex()
