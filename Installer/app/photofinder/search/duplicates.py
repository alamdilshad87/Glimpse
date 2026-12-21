"""Duplicate finder: exact copies (same file content) and near-copies (very similar
place fingerprints, e.g. burst shots or re-saved/resized copies). Lists only:
Glimpse never deletes anything.
"""
from __future__ import annotations

import threading

import numpy as np

from .images import place_index

NEAR_FLOOR = 0.80   # pairs below this are never kept


class _UnionFind:
    def __init__(self):
        self.p: dict[int, int] = {}

    def find(self, a):
        self.p.setdefault(a, a)
        while self.p[a] != a:
            self.p[a] = self.p[self.p[a]]
            a = self.p[a]
        return a

    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.p[max(ra, rb)] = min(ra, rb)


_cache = {"sig": None, "pairs": None}
_lock = threading.Lock()


def near_pairs(con, chunk: int = 2048) -> np.ndarray:
    """All photo pairs with place similarity >= NEAR_FLOOR: array of (a, b, sim). Cached."""
    idx = place_index.refresh(con)
    with _lock:
        if _cache["sig"] == idx.sig and _cache["pairs"] is not None:
            return _cache["pairs"]
        E, ids = idx.emb, idx.photo_ids
        out = []
        for s in range(0, len(E), chunk):
            S = E[s:s + chunk] @ E[s:].T          # only pairs (i, j) with j >= i
            r, c = np.nonzero(S >= NEAR_FLOOR)
            keep = c > r                           # drop self and lower triangle of the block
            r, c = r[keep], c[keep]
            out.append(np.stack([ids[r + s], ids[c + s], S[r, c]], axis=1))
        pairs = np.concatenate(out) if out else np.zeros((0, 3))
        _cache.update(sig=idx.sig, pairs=pairs)
        return pairs


def find_duplicates(con, near: float = 0.95, limit: int = 300) -> list[dict]:
    """Exact-copy groups always come first and stand alone; 'very similar' groups are
    built separately (they may include exact copies too, so nothing is hidden)."""
    done = {r["id"] for r in con.execute("SELECT id FROM photos WHERE status='done'")}
    out = []
    # exact: identical content fingerprint and size
    for r in con.execute(
            "SELECT GROUP_CONCAT(id) ids FROM photos WHERE status='done' AND quick_hash IS NOT NULL"
            " GROUP BY quick_hash, size_bytes HAVING COUNT(*) > 1"):
        ids = sorted(int(x) for x in r["ids"].split(",") if int(x) in done)
        if len(ids) >= 2:
            out.append({"photo_ids": ids, "kind": "exact", "similarity": 1.0})
    exact_sets = [set(g["photo_ids"]) for g in out]
    if near < 1.0:
        uf = _UnionFind()
        best: dict[int, float] = {}
        for a, b, s in near_pairs(con):
            if s >= near:
                a, b = int(a), int(b)
                uf.union(a, b)
                best[a] = max(best.get(a, 0), s)
                best[b] = max(best.get(b, 0), s)
        groups: dict[int, list[int]] = {}
        for x in list(uf.p):
            groups.setdefault(uf.find(x), []).append(x)
        for members in groups.values():
            members = sorted(m for m in members if m in done)
            if len(members) < 2 or set(members) in exact_sets:
                continue  # already shown as exact copies
            out.append({"photo_ids": members, "kind": "similar",
                        "similarity": round(float(max(best.get(m, 0) for m in members)), 3)})
    out.sort(key=lambda g: (g["kind"] != "exact", -len(g["photo_ids"]), -g["similarity"]))
    return out[:limit]
