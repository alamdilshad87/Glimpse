"""Mode B: photos with several people. ALL = every ticked person together, ANY = at least one.

For ALL, one face can only count as one person: the people are matched to distinct
faces in the photo so that the weakest match is as strong as possible (bottleneck
assignment). The photo's score is that weakest match.
"""
from __future__ import annotations

import numpy as np

from .. import config
from .vectors import FaceIndex


def _person_sims(index: FaceIndex, people: list[np.ndarray]) -> np.ndarray:
    """P x N: for each person, each stored face's best match against that person's refs."""
    out = np.empty((len(people), len(index.emb)), np.float32)
    for p, refs in enumerate(people):
        r = np.asarray(refs, np.float32).reshape(-1, 512)
        r = r / np.linalg.norm(r, axis=1, keepdims=True).clip(1e-9)
        out[p] = (index.emb @ r.T).max(axis=1)
    return out


def _matching(ok: np.ndarray) -> list[int] | None:
    """ok: P x M boolean. Give every person (row) a distinct face (column), or None."""
    P, M = ok.shape
    match_of_face = [-1] * M

    def try_person(p, seen):
        for f in range(M):
            if ok[p, f] and not seen[f]:
                seen[f] = True
                if match_of_face[f] == -1 or try_person(match_of_face[f], seen):
                    match_of_face[f] = p
                    return True
        return False

    if not all(try_person(p, [False] * M) for p in range(P)):
        return None
    faces = [-1] * P
    for f, p in enumerate(match_of_face):
        if p >= 0:
            faces[p] = f
    return faces


def bottleneck(sub: np.ndarray) -> tuple[float, list[int]]:
    """sub: P x M scores (people x faces in one photo). Returns (best min score, face idx per person)."""
    P, M = sub.shape
    if M < P:
        return -1.0, []
    for t in np.unique(sub)[::-1]:
        ok = sub >= t
        if not ok.any(axis=1).all():
            continue
        faces = _matching(ok)
        if faces is not None:
            return float(t), faces
    return -1.0, []


def group_scores(index: FaceIndex, people: list[np.ndarray], mode: str = "all",
                 floor: float = config.RESULT_FLOOR, limit: int = 5000) -> list[dict]:
    """Return [{photo_id, score, per_person: [score or None], face_ids: [...]}] best first."""
    if not people or not len(index.emb):
        return []
    S = _person_sims(index, people)                       # P x N
    P = len(people)
    photos, inv = np.unique(index.photo_ids, return_inverse=True)
    best = np.full((P, len(photos)), -1.0, np.float32)
    for p in range(P):
        np.maximum.at(best[p], inv, S[p])

    out = []
    if mode == "any":
        cand = np.where((best >= floor).any(axis=0))[0]
        for j in cand:
            per = [float(b) if b >= floor else None for b in best[:, j]]
            out.append({"photo_id": int(photos[j]), "score": float(best[:, j].max()), "per_person": per})
    else:
        cand = np.where((best >= floor).all(axis=0))[0]
        if cand.size:
            # face rows grouped by photo for the candidates only
            order = np.argsort(inv, kind="stable")
            starts = np.searchsorted(inv[order], np.arange(len(photos)))
            ends = np.searchsorted(inv[order], np.arange(len(photos)), side="right")
            for j in cand:
                rows = order[starts[j]:ends[j]]
                sub = S[:, rows]
                score, faces = bottleneck(sub)
                if score < floor:
                    continue
                out.append({"photo_id": int(photos[j]), "score": score,
                            "per_person": [float(sub[p, f]) for p, f in enumerate(faces)],
                            "face_ids": [int(index.face_ids[rows[f]]) for f in faces]})
    out.sort(key=lambda d: -d["score"])
    return out[:limit]
