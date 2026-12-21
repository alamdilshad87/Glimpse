"""Mode A: find every photo containing a person, from 1+ reference fingerprints."""
from __future__ import annotations

import numpy as np

from .. import config
from .vectors import FaceIndex


def person_scores(index: FaceIndex, refs: np.ndarray, floor: float = config.RESULT_FLOOR,
                  limit: int = 5000) -> list[tuple[int, float, int]]:
    """Return [(photo_id, score, best_face_id)] best first.

    Each stored face is compared with every reference; a face's score is its best
    reference match, and a photo's score is its best face.
    """
    refs = np.asarray(refs, np.float32).reshape(-1, 512)
    if not len(index.emb) or not len(refs):
        return []
    refs = refs / np.linalg.norm(refs, axis=1, keepdims=True).clip(1e-9)
    sims = (index.emb @ refs.T).max(axis=1)
    keep = np.where(sims >= floor)[0]
    if not keep.size:
        return []
    # best face per photo
    order = keep[np.argsort(-sims[keep])]
    best: dict[int, tuple[float, int]] = {}
    for i in order:
        pid = int(index.photo_ids[i])
        if pid not in best:
            best[pid] = (float(sims[i]), int(index.face_ids[i]))
    out = sorted(((p, s, f) for p, (s, f) in best.items()), key=lambda t: -t[1])
    return out[:limit]
