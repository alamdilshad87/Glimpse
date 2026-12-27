"""Group all stored faces into people (v5 "People" page).

1. Only clear faces (big enough, confident detection) form the groups.
2. Each face is linked to its closest look-alikes (k nearest, similarity >= LINK).
3. Chinese Whispers: every face repeatedly takes the label most of its links have.
4. Unclear faces join the group of their closest clear face if it is similar enough.
Names given to groups survive re-grouping: a new group inherits the name most of
its faces had before.
"""
from __future__ import annotations

import random
import time
from collections import Counter, defaultdict

import numpy as np

from . import db

LINK = 0.50          # same-person link threshold (matches the 'Sure' band)
K = 20               # links per face
CORE_MIN_PX = 50     # face width in original pixels
CORE_MIN_SCORE = 0.65
ATTACH = 0.50        # unclear face joins a group at this similarity
MIN_GROUP = 2        # a person needs at least this many faces
ITERATIONS = 15

SCHEMA = """
CREATE TABLE IF NOT EXISTS clusters (
    id INTEGER PRIMARY KEY,
    name TEXT,
    size INTEGER,
    n_photos INTEGER,
    cover_face_id INTEGER,
    created_at REAL
);
"""


def _knn(E: np.ndarray, k: int, thr: float, chunk: int = 2048):
    """For every row: up to k neighbours with similarity >= thr. Returns (rows, cols, sims).

    Only pairs above the threshold are kept (a fast comparison), and only those few are
    sorted, instead of sorting every face against every other face.
    """
    n = len(E)
    R, C, W = [], [], []
    for s in range(0, n, chunk):
        # each pair once: compare this block only with itself and later faces (j > i);
        # links are made two-way when grouping
        S = E[s:s + chunk] @ E[s:].T
        m = len(S)
        S[np.tril_indices(m, 0, m)] = -1
        rr, cc = np.nonzero(S >= thr)
        if not len(rr):
            continue
        ww = S[rr, cc]
        cc = cc + s
        # keep the k most similar per row: sort by (row, -sim) and rank within each row
        order = np.lexsort((-ww, rr))
        rr, cc, ww = rr[order], cc[order], ww[order]
        starts = np.r_[0, np.nonzero(np.diff(rr))[0] + 1]
        rank = np.arange(len(rr)) - np.repeat(starts, np.diff(np.r_[starts, len(rr)]))
        keep = rank < k
        R.append(rr[keep] + s); C.append(cc[keep]); W.append(ww[keep])
    if not R:
        return np.zeros(0, int), np.zeros(0, int), np.zeros(0, np.float32)
    return np.concatenate(R), np.concatenate(C), np.concatenate(W).astype(np.float32)


def chinese_whispers(n: int, rows, cols, w, iterations: int = ITERATIONS, seed: int = 0) -> np.ndarray:
    nbrs: list[list[tuple[int, float]]] = [[] for _ in range(n)]
    for a, b, x in zip(rows.tolist(), cols.tolist(), w.tolist()):
        nbrs[a].append((b, x))
        nbrs[b].append((a, x))
    labels = list(range(n))
    order = list(range(n))
    rng = random.Random(seed)
    for _ in range(iterations):
        rng.shuffle(order)
        changed = 0
        for i in order:
            if not nbrs[i]:
                continue
            acc: dict[int, float] = defaultdict(float)
            for j, x in nbrs[i]:
                acc[labels[j]] += x
            best = max(acc.items(), key=lambda t: t[1])[0]
            if best != labels[i]:
                labels[i] = best
                changed += 1
        if changed == 0:
            break
    return np.array(labels)


def group_faces(con, progress=None) -> dict:
    con.executescript(SCHEMA)
    t0 = time.time()
    rows = con.execute(
        "SELECT f.id, f.photo_id, f.emb, f.face_size, f.det_score FROM faces f"
        " JOIN photos p ON p.id=f.photo_id WHERE p.status='done' ORDER BY f.id").fetchall()
    if not rows:
        return {"faces": 0, "clear_faces": 0, "people": 0, "grouped_faces": 0, "seconds": 0.0}
    fid = np.array([r["id"] for r in rows])
    pid = np.array([r["photo_id"] for r in rows])
    E = np.stack([db.blob_to_emb(r["emb"]) for r in rows]).astype(np.float32)
    size = np.array([r["face_size"] or 0 for r in rows], np.float32)
    score = np.array([r["det_score"] or 0 for r in rows], np.float32)
    core = (size >= CORE_MIN_PX) & (score >= CORE_MIN_SCORE)
    ci = np.nonzero(core)[0]
    if progress:
        progress("linking faces")
    r_, c_, w_ = _knn(E[ci], K, LINK)
    if progress:
        progress("grouping")
    lab_core = chinese_whispers(len(ci), r_, c_, w_)
    labels = np.full(len(rows), -1)
    labels[ci] = lab_core
    # unclear faces join their closest clear face's group
    oi = np.nonzero(~core)[0]
    if len(oi) and len(ci):
        for s in range(0, len(oi), 2048):
            part = oi[s:s + 2048]
            S = E[part] @ E[ci].T
            j = S.argmax(axis=1)
            ok = S[np.arange(len(part)), j] >= ATTACH
            labels[part[ok]] = lab_core[j[ok]]
    # drop tiny groups
    counts = Counter(labels[labels >= 0].tolist())
    labels = np.array([l if l >= 0 and counts[l] >= MIN_GROUP else -1 for l in labels])

    # carry names over from the previous grouping
    old_name = {r["id"]: r["name"] for r in con.execute(
        "SELECT f.id, c.name FROM faces f JOIN clusters c ON c.id=f.person_id WHERE c.name IS NOT NULL")}
    groups: dict[int, list[int]] = defaultdict(list)
    for i, l in enumerate(labels.tolist()):
        if l >= 0:
            groups[l].append(i)
    with con:
        con.execute("UPDATE faces SET person_id=NULL")
        con.execute("DELETE FROM clusters")
        n_people = 0
        for members in sorted(groups.values(), key=len, reverse=True):
            names = Counter(old_name[fid[i]] for i in members if fid[i] in old_name)
            name = None
            if names:
                nm, votes = names.most_common(1)[0]
                if votes >= max(1, 0.3 * len(members)) or votes >= 0.5 * sum(names.values()):
                    name = nm
            # cover = clearest face: big and confident
            cover = members[int(np.argmax(size[members] * score[members]))]
            cid = con.execute(
                "INSERT INTO clusters(name, size, n_photos, cover_face_id, created_at) VALUES (?,?,?,?,?)",
                (name, len(members), len(set(pid[members].tolist())), int(fid[cover]), time.time())).lastrowid
            con.executemany("UPDATE faces SET person_id=? WHERE id=?", [(cid, int(fid[i])) for i in members])
            n_people += 1
    return {"faces": len(rows), "clear_faces": int(core.sum()), "people": n_people,
            "grouped_faces": int((labels >= 0).sum()), "seconds": round(time.time() - t0, 1)}


def representatives(con, cluster_ids: list[int], n: int = 8) -> list[dict]:
    """The n faces closest to the centre of these groups (good search references)."""
    ph = ",".join("?" * len(cluster_ids))
    rows = con.execute(f"SELECT id, emb FROM faces WHERE person_id IN ({ph})", cluster_ids).fetchall()
    if not rows:
        return []
    E = np.stack([db.blob_to_emb(r["emb"]) for r in rows])
    c = E.mean(axis=0)
    c /= max(1e-9, float(np.linalg.norm(c)))
    order = np.argsort(-(E @ c))[:n]
    return [{"face_id": rows[i]["id"], "emb": E[i]} for i in order]


def name_cluster(con, cluster_id: int, name: str | None) -> None:
    """Name a group (same name on two groups = same person). Also keeps a saved person
    with that name up to date, so it can be used in One person / Group search."""
    name = (name or "").strip() or None
    con.executescript(SCHEMA)
    old = con.execute("SELECT name FROM clusters WHERE id=?", (cluster_id,)).fetchone()
    with con:
        con.execute("UPDATE clusters SET name=? WHERE id=?", (name, cluster_id))
    for nm in {name, old["name"] if old else None} - {None}:
        _sync_saved_person(con, nm)


def _sync_saved_person(con, name: str) -> None:
    import base64

    from . import config

    ids = [r["id"] for r in con.execute("SELECT id FROM clusters WHERE name=?", (name,))]
    with con:
        row = con.execute("SELECT id FROM people WHERE name=?", (name,)).fetchone()
        if not ids:
            return  # keep any saved person the user made by hand
        if row is None:
            pid = con.execute("INSERT INTO people(name, created_at) VALUES (?,?)", (name, time.time())).lastrowid
        else:
            pid = row["id"]
        con.execute("DELETE FROM person_refs WHERE person_id=?", (pid,))
        for r in representatives(con, ids, n=8):
            fp = config.FACETHUMBS_DIR / f"{r['face_id']}.webp"
            crop = f"data:image/webp;base64,{base64.b64encode(fp.read_bytes()).decode()}" if fp.exists() else None
            con.execute("INSERT INTO person_refs(person_id, emb, crop, added_at) VALUES (?,?,?,?)",
                        (pid, db.emb_to_blob(r["emb"]), crop, time.time()))
