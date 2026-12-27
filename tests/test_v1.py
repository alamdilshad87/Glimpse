"""v1 tests. Run:  .venv\\Scripts\\python -m pytest -q"""
from __future__ import annotations

import ast
import hashlib
import importlib
import os
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture()
def env(tmp_path, monkeypatch):
    """Fresh data dir + a fake photo source folder in tmp."""
    data = tmp_path / "data"
    monkeypatch.setenv("PHOTOFINDER_DATA", str(data))
    import photofinder.config as config
    importlib.reload(config)
    for m in ("db", "safe_fs", "export", "imaging"):
        importlib.reload(importlib.import_module(f"photofinder.{m}"))
    src = tmp_path / "photos"
    (src / "2019" / "Trip").mkdir(parents=True)
    rng = np.random.default_rng(0)
    for i in range(4):
        arr = rng.integers(0, 255, (600, 800, 3), dtype=np.uint8)
        Image.fromarray(arr).save(src / "2019" / "Trip" / f"IMG_{i}.jpg", quality=95)
    Image.new("RGB", (64, 64)).save(src / "icon.png")  # tiny -> skipped
    (src / "notes.txt").write_text("not a photo")
    return config, src, data


def _snapshot(folder: Path) -> dict:
    out = {}
    for p in sorted(folder.rglob("*")):
        if p.is_file():
            st = p.stat()
            out[str(p)] = (st.st_size, st.st_mtime_ns, hashlib.sha1(p.read_bytes()).hexdigest())
        else:
            out[str(p)] = "dir"
    return out


def test_safe_fs_has_no_write_functions():
    tree = ast.parse((ROOT / "photofinder" / "safe_fs.py").read_text(encoding="utf-8"))
    names = {n.name for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)}
    banned = {"remove", "unlink", "rename", "move", "delete", "write", "rmtree", "replace"}
    assert not any(b in n.lower() for n in names for b in banned), names
    src = (ROOT / "photofinder" / "safe_fs.py").read_text(encoding="utf-8")
    for bad in ("os.remove", "os.unlink", "os.rename", "shutil.move", "rmtree", ".unlink(", ".write_bytes", ".write_text"):
        assert bad not in src


def test_only_safe_fs_opens_photo_files():
    """No other module opens files from a photo source for reading/writing directly."""
    for p in (ROOT / "photofinder").rglob("*.py"):
        if p.name == "safe_fs.py":
            continue
        txt = p.read_text(encoding="utf-8")
        assert "os.remove" not in txt and "shutil.move" not in txt and "os.rename" not in txt, p


def test_scan_and_index_never_touch_source(env, monkeypatch):
    config, src, data = env
    from photofinder import db, safe_fs
    from photofinder.indexer import scan as scan_mod, pipeline

    before = _snapshot(src)
    con = db.connect()
    did = db.upsert_drive(con, "TEST-0001", "test", src.drive)
    rel = str(src.resolve())[len(src.resolve().anchor):]
    db.add_source(con, did, rel)
    con.commit()
    monkeypatch.setattr(scan_mod, "find_letter", lambda *a, **k: src.drive)
    monkeypatch.setattr(pipeline, "source_path", lambda s: src)

    r = scan_mod.scan_source(con, db.list_sources(con)[0])
    assert r.seen == 5 and r.new == 5  # 4 jpg + icon.png (txt ignored)
    assert con.execute("SELECT COUNT(*) FROM photos WHERE status='skipped'").fetchone()[0] == 1

    class FakeModel:
        def analyze(self, rgb, **k):
            return []
    monkeypatch.setattr(pipeline, "get_model", lambda: FakeModel())
    st = pipeline.run_faces(con)
    assert st["done"] == 4 and st["errors"] == 0
    # resume: nothing left to do
    assert pipeline.run_faces(con)["total"] == 0
    # incremental: unchanged scan finds nothing new
    r2 = scan_mod.scan_source(con, db.list_sources(con)[0])
    assert r2.new == 0 and r2.changed == 0 and r2.missing == 0

    assert _snapshot(src) == before, "photo source was modified!"
    assert not any(p.suffix in (".db", ".webp") for p in src.rglob("*"))
    assert list((data / "thumbs").rglob("*.webp")), "thumbnails should be in data dir"


def test_person_scores_ranking():
    from photofinder.search.person import person_scores
    from photofinder.search.vectors import FaceIndex

    rng = np.random.default_rng(1)
    a = rng.normal(size=512).astype(np.float32); a /= np.linalg.norm(a)
    noise = rng.normal(size=(6, 512)).astype(np.float32)
    noise /= np.linalg.norm(noise, axis=1, keepdims=True)
    near = a + 0.3 * noise[0]; near /= np.linalg.norm(near)
    idx = FaceIndex()
    idx.emb = np.stack([near, noise[1], noise[2], a]).astype(np.float32)
    idx.face_ids = np.array([10, 11, 12, 13])
    idx.photo_ids = np.array([1, 1, 2, 3])  # photo 1 has near + random face
    out = person_scores(idx, a[None])
    assert [o[0] for o in out] == [3, 1]
    assert out[0][1] > 0.99 and out[1][2] == 10


def test_copy_never_overwrites_and_refuses_source(env, monkeypatch, tmp_path):
    config, src, data = env
    from photofinder import db, export

    con = db.connect()
    did = db.upsert_drive(con, "TEST-0002", "test", src.drive)
    rel_root = str(src.resolve())[len(src.resolve().anchor):]
    db.add_source(con, did, rel_root)
    f = src / "2019" / "Trip" / "IMG_0.jpg"
    rel = str(f.resolve())[len(f.resolve().anchor):]
    pid = con.execute("INSERT INTO photos(drive_id, rel_path, status) VALUES (?,?, 'done')", (did, rel)).lastrowid
    con.commit()
    monkeypatch.setattr(export, "find_letter", lambda *a, **k: src.drive)

    with pytest.raises(ValueError):
        export.copy_photos(con, [pid], str(src / "2019"))

    dest = tmp_path / "out"
    dest.mkdir()
    (dest / "IMG_0.jpg").write_bytes(b"existing")
    before = _snapshot(src)
    r = export.copy_photos(con, [pid], str(dest))
    r2 = export.copy_photos(con, [pid], str(dest))
    assert (dest / "IMG_0.jpg").read_bytes() == b"existing"
    assert (dest / "IMG_0 (2).jpg").exists() and (dest / "IMG_0 (3).jpg").exists()
    assert len(r["copied"]) == 1 and len(r2["copied"]) == 1
    assert (dest / "IMG_0 (2).jpg").read_bytes() == f.read_bytes()
    assert _snapshot(src) == before


def test_server_listens_on_localhost_only():
    from photofinder import config
    assert config.HOST == "127.0.0.1"


def test_page_loads_nothing_from_internet():
    for p in (ROOT / "photofinder" / "web" / "static").iterdir():
        if p.suffix.lower() not in (".html", ".js", ".css", ".svg", ".json"):
            continue  # images such as favicon.png
        txt = p.read_text(encoding="utf-8")
        assert "http://" not in txt and "https://" not in txt, p


@pytest.mark.skipif(not (ROOT / "models" / "buffalo_l" / "w600k_r50.onnx").exists(), reason="models not downloaded")
def test_face_model_loads_and_embeds():
    from photofinder.models.faces import get_model
    m = get_model()
    crop = np.full((112, 112, 3), 128, np.uint8)
    e = m.embed([crop, crop])
    assert e.shape == (2, 512) and abs(np.linalg.norm(e[0]) - 1) < 1e-4
    assert m.analyze(np.zeros((480, 640, 3), np.uint8)) == []


# ---------------- v2: group search ----------------

def _unit(rng, n=1):
    v = rng.normal(size=(n, 512)).astype(np.float32)
    return v / np.linalg.norm(v, axis=1, keepdims=True)


def _near(v, rng, amount=0.3):
    w = v + amount * _unit(rng)[0]
    return (w / np.linalg.norm(w)).astype(np.float32)


def _index(faces):
    """faces: list of (photo_id, emb)"""
    from photofinder.search.vectors import FaceIndex
    idx = FaceIndex()
    idx.emb = np.stack([e for _, e in faces]).astype(np.float32)
    idx.photo_ids = np.array([p for p, _ in faces])
    idx.face_ids = np.arange(100, 100 + len(faces))
    return idx


def test_group_all_and_any():
    from photofinder.search.group import group_scores
    rng = np.random.default_rng(7)
    A, B, C = _unit(rng, 3)
    idx = _index([
        (1, _near(A, rng)), (1, _near(B, rng)),            # A + B together
        (2, _near(A, rng)),                                # A alone
        (3, _near(B, rng)), (3, _unit(rng)[0]),            # B + stranger
        (4, _near(A, rng)), (4, _near(B, rng)), (4, _near(C, rng)),  # all three
        (5, _unit(rng)[0]),                                # stranger only
    ])
    all_ab = group_scores(idx, [A[None], B[None]], "all")
    assert sorted(h["photo_id"] for h in all_ab) == [1, 4]
    assert all(len(h["per_person"]) == 2 and min(h["per_person"]) == h["score"] for h in all_ab)
    any_ab = group_scores(idx, [A[None], B[None]], "any")
    assert sorted(h["photo_id"] for h in any_ab) == [1, 2, 3, 4]
    p2 = next(h for h in any_ab if h["photo_id"] == 2)
    assert p2["per_person"][0] is not None and p2["per_person"][1] is None
    all_abc = group_scores(idx, [A[None], B[None], C[None]], "all")
    assert [h["photo_id"] for h in all_abc] == [4]


def test_group_one_face_counts_as_one_person():
    """Two very similar people must not both be matched to the same single face."""
    from photofinder.search.group import bottleneck, group_scores
    rng = np.random.default_rng(3)
    A = _unit(rng)[0]
    A2 = _near(A, rng, 0.15)          # A's look-alike
    idx = _index([(1, A)])            # photo with ONE face
    assert group_scores(idx, [A[None], A2[None]], "all") == []
    # bottleneck picks the assignment whose weakest link is strongest
    sub = np.array([[0.9, 0.8], [0.85, 0.3]], np.float32)  # person0 x face, person1 x face
    score, faces = bottleneck(sub)
    assert faces == [1, 0] and abs(score - 0.8) < 1e-6


def test_group_api(env):
    """End-to-end through the web API with a DB of generated fingerprints."""
    config, src, data = env
    import importlib
    from fastapi.testclient import TestClient
    from photofinder import db
    import photofinder.search.vectors as vectors
    importlib.reload(vectors)
    import photofinder.web.app as webapp
    importlib.reload(webapp)

    rng = np.random.default_rng(11)
    A, B = _unit(rng, 2)
    con = db.connect()
    did = db.upsert_drive(con, "TEST-0003", "test", "Z:")
    for pid, embs in [(1, [_near(A, rng), _near(B, rng)]), (2, [_near(A, rng)]), (3, [_unit(rng)[0]])]:
        con.execute("INSERT INTO photos(id, drive_id, rel_path, status) VALUES (?,?,?, 'done')",
                    (pid, did, f"p/{pid}.jpg"))
        for e in embs:
            con.execute("INSERT INTO faces(photo_id, emb) VALUES (?,?)", (pid, db.emb_to_blob(e)))
    con.commit()
    webapp.find_letter = lambda *a, **k: None   # drive "unplugged": search must still work
    c = TestClient(webapp.app)
    r = c.post("/api/search/group", json={"people": [[A.tolist()], [B.tolist()]], "mode": "all"}).json()
    assert [x["id"] for x in r["results"]] == [1] and r["results"][0]["connected"] is False
    r = c.post("/api/search/group", json={"people": [[A.tolist()], [B.tolist()]], "mode": "any"}).json()
    assert sorted(x["id"] for x in r["results"]) == [1, 2]
    assert c.post("/api/search/group", json={"people": [], "mode": "all"}).status_code == 400
    assert c.post("/api/search/group", json={"people": [[A.tolist()]], "mode": "xx"}).status_code == 400
    r = c.post("/api/search/person", json={"refs": [A.tolist()]}).json()
    assert sorted(x["id"] for x in r["results"]) == [1, 2]


# ---------------- v3 / v4: place + text ----------------

def test_place_gps_bonus_and_penalty():
    from photofinder.search.images import ImageIndex, place_scores
    rng = np.random.default_rng(2)
    q = _unit(rng)[0]
    idx = ImageIndex("place")
    idx.emb = np.stack([_near(q, rng, 0.55), _near(q, rng, 0.5), _near(q, rng, 0.5), _unit(rng)[0]]).astype(np.float32)
    idx.photo_ids = np.array([1, 2, 3, 4])
    here = (23.3441, 85.3096)
    idx.lat = np.array([here[0] + 0.0005, here[0] + 1.0, np.nan, np.nan])   # ~55 m away, ~111 km away, no GPS, no GPS
    idx.lon = np.array([here[1], here[1], np.nan, np.nan])
    plain = {r["id"]: r for r in place_scores(idx, q)}
    boosted = {r["id"]: r for r in place_scores(idx, q, gps=here)}
    assert abs(boosted[1]["score"] - plain[1]["score"] - 0.10) < 1e-3 and boosted[1]["distance_m"] < 100
    assert abs(plain[2]["score"] - boosted[2]["score"] - 0.05) < 1e-3
    assert boosted[3]["score"] == plain[3]["score"] and boosted[3]["distance_m"] is None
    assert boosted[1]["look"] == plain[1]["look"]


def test_image_step_reads_thumbnails_only_and_resumes(env, monkeypatch):
    config, src, data = env
    import importlib
    from photofinder import db, safe_fs
    import photofinder.indexer.image_steps as steps
    importlib.reload(steps)

    def no_drive(*a, **k):
        raise AssertionError("place/text step must not read the photo drive")
    monkeypatch.setattr(safe_fs, "read_bytes", no_drive)
    con = db.connect()
    did = db.upsert_drive(con, "TEST-0004", "test", "Z:")
    for pid in range(1, 8):
        rel = f"{pid % 256:02x}/{(pid // 256) % 256:02x}/{pid}.webp"
        p = config.THUMBS_DIR / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (320, 240), (pid * 30, 80, 120)).save(p)
        con.execute("INSERT INTO photos(id, drive_id, rel_path, status, thumb_path) VALUES (?,?,?, 'done', ?)",
                    (pid, did, f"x\{pid}.jpg", rel))
    con.commit()
    calls = []

    def fake_model(kind):
        def embed(imgs):
            calls.append(len(imgs))
            return [np.full(8, float(im[0, 0, 0]), np.float32) for im in imgs]
        return embed, "fake", "fake_v1"
    monkeypatch.setattr(steps, "_model", fake_model)
    st = steps.run_image_step(con, "place", limit=3, batch=2, commit_every=1)
    assert st["done"] == 3
    st = steps.run_image_step(con, "place", batch=2, commit_every=1)
    assert st["done"] == 4 and st["total"] == 4
    assert steps.run_image_step(con, "place")["total"] == 0
    assert con.execute("SELECT COUNT(*) FROM image_embeddings WHERE kind='place'").fetchone()[0] == 7
    assert con.execute("SELECT COUNT(*) FROM photos WHERE place_done=1 AND text_done=0").fetchone()[0] == 7


@pytest.mark.skipif(not (ROOT / "models" / "dinov2_small" / "model.onnx").exists(), reason="place model not downloaded")
def test_place_model_ranks_drawn_scenes():
    """Drawn test scenes (not real photos): same scene must come first."""
    from PIL import ImageDraw
    from photofinder.models.place import get_model
    from photofinder.search.images import ImageIndex, place_scores

    def scene(kind, dx):
        im = Image.new("RGB", (320, 240), (130, 180, 230))
        d = ImageDraw.Draw(im)
        d.rectangle((0, 170, 320, 240), fill=(70, 140, 60))
        if kind == "tower":
            d.rectangle((140 + dx, 30, 180 + dx, 170), fill=(150, 60, 50))
        elif kind == "house":
            d.rectangle((80 + dx, 110, 220 + dx, 170), fill=(230, 220, 200))
            d.polygon([(70 + dx, 110), (150 + dx, 60), (230 + dx, 110)], fill=(140, 40, 40))
        else:
            d.ellipse((100 + dx, 60, 220 + dx, 180), fill=(250, 250, 245))
        return np.asarray(im)

    m = get_model()
    kinds = ["tower", "house", "dome"]
    lib = [(k, dx) for k in kinds for dx in (-25, -10, 5, 20)]
    emb = m.embed([scene(k, dx) for k, dx in lib])
    idx = ImageIndex("place", center=True)
    idx.mean = emb.mean(0)
    c = emb - idx.mean
    idx.emb = (c / np.linalg.norm(c, axis=1, keepdims=True)).astype(np.float32)
    idx.photo_ids = np.arange(len(lib))
    idx.lat = np.full(len(lib), np.nan)
    idx.lon = idx.lat.copy()
    for k in kinds:
        top = place_scores(idx, m.embed([scene(k, 12)])[0], limit=4)
        assert all(lib[r["id"]][0] == k for r in top), (k, top)


@pytest.mark.skipif(not (ROOT / "models" / "clip_b32" / "text_model.onnx").exists(), reason="text model not downloaded")
def test_text_model_matches_words_to_drawn_pictures():
    """Plain drawn pictures (not real photos): the right words should score highest."""
    from PIL import ImageDraw
    from photofinder.models.text import get_model
    m = get_model()

    red = Image.new("RGB", (320, 240), (220, 30, 30))
    sky = Image.new("RGB", (320, 240), (110, 170, 240))
    ImageDraw.Draw(sky).ellipse((230, 20, 290, 80), fill=(255, 230, 60))
    grass = Image.new("RGB", (320, 240), (60, 150, 50))
    imgs = m.embed_images([np.asarray(red), np.asarray(sky), np.asarray(grass)])
    for word, want in [("a red color", 0), ("the sun in a blue sky", 1), ("green grass", 2)]:
        e = m.embed_text(f"a photo of {word}")
        assert int(np.argmax(imgs @ e)) == want, word


def test_browser_never_shows_stale_pages_or_thumbnails(env):
    config, src, data = env
    import importlib
    from fastapi.testclient import TestClient
    from photofinder import db
    import photofinder.web.app as webapp
    importlib.reload(webapp)
    con = db.connect()
    gen1 = db.get_setting(con, "generation")
    did = db.upsert_drive(con, "TEST-0005", "test", "Z:")
    con.execute("INSERT INTO photos(id, drive_id, rel_path, status, quick_hash) VALUES (1, ?, 'a.jpg', 'done', 'abcdef1234')", (did,))
    con.commit()
    p = config.THUMBS_DIR / "01/00/1.webp"
    p.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (32, 32)).save(p)
    webapp.find_letter = lambda *a, **k: None
    c = TestClient(webapp.app)
    assert c.get("/").headers["cache-control"] == "no-cache"
    assert c.get("/static/app.js").headers["cache-control"] == "no-cache"
    assert c.get("/thumb/1").headers["cache-control"] == "no-cache"
    v = webapp._with_meta(con, [{"id": 1, "score": 0.9}])[0]["v"]
    assert v == f"{gen1}abcdef12"
    assert db.get_setting(db.connect(), "generation") == gen1   # stable across connections


# ---------------- v5: people groups, duplicates, lock ----------------

def _fake_faces_db(con, rng, people=5, per=20, extra_blurry=10):
    """Generated fingerprints for fake people. Returns {face_id: person index}."""
    from photofinder import db
    did = db.upsert_drive(con, "TEST-0006", "test", "Z:")
    centres = _unit(rng, people)
    truth, pid = {}, 0
    for p in range(people):
        for j in range(per):
            pid += 1
            con.execute("INSERT INTO photos(id, drive_id, rel_path, status) VALUES (?,?,?, 'done')", (pid, did, f"p{pid}.jpg"))
            fid = con.execute("INSERT INTO faces(photo_id, emb, face_size, det_score) VALUES (?,?,?,?)",
                              (pid, db.emb_to_blob(_near(centres[p], rng, 0.8)), 120.0, 0.9)).lastrowid
            truth[fid] = p
    for j in range(extra_blurry):   # small, unsure faces of person 0
        pid += 1
        con.execute("INSERT INTO photos(id, drive_id, rel_path, status) VALUES (?,?,?, 'done')", (pid, did, f"b{pid}.jpg"))
        fid = con.execute("INSERT INTO faces(photo_id, emb, face_size, det_score) VALUES (?,?,?,?)",
                          (pid, db.emb_to_blob(_near(centres[0], rng, 0.7)), 30.0, 0.6)).lastrowid
        truth[fid] = 0
    con.commit()
    return truth, centres


def test_group_faces_finds_people_and_keeps_names(env):
    config, src, data = env
    from collections import Counter
    from photofinder import db, people
    rng = np.random.default_rng(21)
    con = db.connect()
    truth, centres = _fake_faces_db(con, rng)
    g = people.group_faces(con)
    assert g["people"] == 5, g
    rows = con.execute("SELECT id, person_id FROM faces").fetchall()
    by_cluster = {}
    for r in rows:
        assert r["person_id"] is not None, "every fake face should be grouped"
        by_cluster.setdefault(r["person_id"], []).append(truth[r["id"]])
    for members in by_cluster.values():          # each group = exactly one fake person
        assert len(set(members)) == 1, Counter(members)

    # name person 0's group; it becomes a saved person usable in searches
    cid0 = next(c for c, m in by_cluster.items() if m[0] == 0)
    people.name_cluster(con, cid0, "Asha")
    saved = con.execute("SELECT p.id, COUNT(r.id) n FROM people p JOIN person_refs r ON r.person_id=p.id"
                        " WHERE p.name='Asha'").fetchone()
    assert saved["n"] >= 1

    # more photos of Asha arrive, regroup: the name must survive
    did = con.execute("SELECT id FROM drives").fetchone()[0]
    for k in range(5):
        pid = con.execute("INSERT INTO photos(drive_id, rel_path, status) VALUES (?,?, 'done')", (did, f"new{k}.jpg")).lastrowid
        con.execute("INSERT INTO faces(photo_id, emb, face_size, det_score) VALUES (?,?,?,?)",
                    (pid, db.emb_to_blob(_near(centres[0], rng, 0.8)), 120.0, 0.9))
    con.commit()
    people.group_faces(con)
    named = con.execute("SELECT id, size FROM clusters WHERE name='Asha'").fetchall()
    assert len(named) == 1 and named[0]["size"] == 20 + 10 + 5


def test_duplicates_exact_and_similar_never_delete(env):
    config, src, data = env
    from photofinder import db
    import importlib
    import photofinder.search.images as images
    importlib.reload(images)
    import photofinder.search.duplicates as dups
    importlib.reload(dups)
    rng = np.random.default_rng(5)
    con = db.connect()
    did = db.upsert_drive(con, "TEST-0007", "test", "Z:")
    base = _unit(rng, 4)
    plan = [  # (quick_hash, place embedding)
        ("h1", base[0]), ("h1", base[0]),                     # exact copies
        ("h2", base[1]), ("h3", _near(base[1], rng, 0.05)),    # burst-like near copies
        ("h4", base[2]), ("h5", base[3]),                     # unrelated
    ]
    for i, (h, e) in enumerate(plan, start=1):
        con.execute("INSERT INTO photos(id, drive_id, rel_path, status, quick_hash, size_bytes) VALUES (?,?,?, 'done', ?, 1000)",
                    (i, did, f"d{i}.jpg", h))
        con.execute("INSERT INTO image_embeddings(photo_id, kind, model_version, emb) VALUES (?, 'place', 't', ?)",
                    (i, db.emb_to_blob(e)))
    con.commit()
    before = con.execute("SELECT COUNT(*) FROM photos").fetchone()[0]
    groups = dups.find_duplicates(con, near=0.95)
    kinds = sorted((g["kind"], tuple(g["photo_ids"])) for g in groups)
    assert ("exact", (1, 2)) in kinds and ("similar", (3, 4)) in kinds and len(groups) == 2
    only_exact = dups.find_duplicates(con, near=1.0)
    assert [g["photo_ids"] for g in only_exact] == [[1, 2]]
    assert con.execute("SELECT COUNT(*) FROM photos").fetchone()[0] == before
    assert not any(n in open(dups.__file__, encoding="utf-8").read() for n in ("DELETE", "remove(", "unlink"))


def test_only_one_scan_at_a_time(env):
    config, src, data = env
    import importlib
    import photofinder.indexer.lock as lock_mod
    importlib.reload(lock_mod)
    a, b = lock_mod.IndexLock(), lock_mod.IndexLock()
    assert a.acquire()
    assert not b.acquire(), "second scan must be refused while the first runs"
    a.release()
    assert b.acquire()
    b.release()


def test_people_and_duplicates_api(env):
    config, src, data = env
    import importlib
    from fastapi.testclient import TestClient
    from photofinder import db, people
    import photofinder.web.app as webapp
    importlib.reload(webapp)
    rng = np.random.default_rng(8)
    con = db.connect()
    truth, _ = _fake_faces_db(con, rng, people=3, per=6, extra_blurry=0)
    people.group_faces(con)
    webapp.find_letter = lambda *a, **k: None
    c = TestClient(webapp.app)
    r = c.get("/api/clusters").json()
    assert len(r["clusters"]) == 3 and r["faces_total"] == 18
    cid = r["clusters"][0]["id"]
    assert c.post(f"/api/clusters/{cid}/name", json={"name": "Ravi"}).json()["ok"]
    refs = c.get(f"/api/clusters/{cid}/refs").json()
    assert refs["name"] == "Ravi" and 1 <= len(refs["refs"]) <= 8 and len(refs["refs"][0]["emb"]) == 512
    found = c.post("/api/search/person", json={"refs": [x["emb"] for x in refs["refs"]]}).json()["results"]
    assert len(found) == 6
    assert any(p["name"] == "Ravi" for p in c.get("/api/people").json())
    saved = c.post("/api/people", json={"name": "Asha", "refs": [{"emb": refs["refs"][0]["emb"], "crop": "data:x"}]})
    assert saved.status_code == 200
    asha = [p for p in c.get("/api/people").json() if p["name"] == "Asha"][0]
    assert asha["crop"] == "data:x" and asha["n_refs"] == 1    # face shown on the saved-person chip
    # opening a folder in Explorer only works for folders that exist
    assert c.post("/api/open-path", json={"path": str(data / "does-not-exist")}).status_code == 404
    assert c.post("/api/open-path", json={"path": "relative\\folder"}).status_code == 404
    assert c.get("/api/duplicates?near=0.95").status_code == 200
    assert "running" in c.get("/api/update-status").json()


def test_phone_mpo_jpegs_are_photos_but_stickers_are_skipped(tmp_path):
    """Regression: phone JPEGs in MPO format (photo + small extra pictures) were skipped as 'animated'."""
    import io
    from photofinder import imaging
    rng = np.random.default_rng(0)
    big = Image.fromarray(rng.integers(0, 255, (600, 800, 3), dtype=np.uint8))
    small = big.resize((160, 120))

    buf = io.BytesIO()
    big.save(buf, "MPO", save_all=True, append_images=[small, small])
    data = buf.getvalue()
    with Image.open(io.BytesIO(data)) as im:
        assert im.format == "MPO" and im.n_frames == 3
    dec = imaging.decode(data, ".jpg")                     # must NOT raise SkipImage
    assert (dec.width, dec.height) == (800, 600)

    for fmt, ext in (("GIF", ".gif"), ("WEBP", ".webp"), ("PNG", ".png")):
        b = io.BytesIO()
        big.save(b, fmt, save_all=True, append_images=[small.resize((800, 600))], duration=100, loop=0)
        with pytest.raises(imaging.SkipImage):
            imaging.decode(b.getvalue(), ext)


def test_requeue_wrongly_skipped_jpegs(env):
    config, src, data = env
    from photofinder import db
    from photofinder.indexer.scan import requeue_misskipped
    con = db.connect()
    did = db.upsert_drive(con, "TEST-0008", "test", "Z:")
    con.executemany("INSERT INTO photos(drive_id, rel_path, status, skip_reason) VALUES (?,?,?,?)", [
        (did, "a\IMG_1.jpg", "skipped", "animated image"),
        (did, "a\IMG_2.JPEG", "skipped", "animated image"),
        (did, "a\sticker.webp", "skipped", "animated image"),
        (did, "a\tiny.jpg", "skipped", "too small (64x64)"),
    ])
    con.commit()
    assert requeue_misskipped(con) == 2
    st = dict(con.execute("SELECT rel_path, status FROM photos").fetchall())
    assert st["a\IMG_1.jpg"] == st["a\IMG_2.JPEG"] == "pending"
    assert st["a\sticker.webp"] == st["a\tiny.jpg"] == "skipped"
    assert requeue_misskipped(con) == 0


def test_faces_step_does_not_stop_the_steps_after_it(env, monkeypatch):
    """Regression: run_faces set the caller's stop signal, so `index` skipped place, text and grouping."""
    import threading
    config, src, data = env
    from photofinder import db
    from photofinder.indexer import scan as scan_mod, pipeline

    con = db.connect()
    did = db.upsert_drive(con, "TEST-0009", "test", src.drive)
    db.add_source(con, did, str(src.resolve())[len(src.resolve().anchor):])
    con.commit()
    monkeypatch.setattr(scan_mod, "find_letter", lambda *a, **k: src.drive)
    monkeypatch.setattr(pipeline, "source_path", lambda s: src)

    class FakeModel:
        def analyze(self, rgb, **k):
            return []
    monkeypatch.setattr(pipeline, "get_model", lambda: FakeModel())
    scan_mod.scan_source(con, db.list_sources(con)[0])

    paused = threading.Event()
    paused.set()                                    # Ctrl+C before the first photo: nothing is processed
    assert pipeline.run_faces(con, stop=paused)["done"] == 0

    stop = threading.Event()
    assert pipeline.run_faces(con, stop=stop)["done"] == 4
    assert not stop.is_set()


def test_index_finishes_every_step_when_no_photo_has_a_face(env, monkeypatch, capsys):
    """Regression: grouping crashed with KeyError after indexing photos without any faces."""
    import types
    config, src, data = env
    from photofinder import cli, db
    from photofinder.indexer import image_steps, pipeline, scan as scan_mod
    import photofinder.models.faces as faces

    con = db.connect()
    did = db.upsert_drive(con, "TEST-0010", "test", src.drive)
    db.add_source(con, did, str(src.resolve())[len(src.resolve().anchor):])
    con.commit()
    monkeypatch.setattr(scan_mod, "find_letter", lambda *a, **k: src.drive)
    monkeypatch.setattr(pipeline, "source_path", lambda s: src)
    model = types.SimpleNamespace(runner=types.SimpleNamespace(name="fake"), analyze=lambda rgb, **k: [])
    monkeypatch.setattr(faces, "get_model", lambda: model)
    monkeypatch.setattr(pipeline, "get_model", lambda: model)
    monkeypatch.setattr(image_steps, "models_present", lambda kind: True)
    monkeypatch.setattr(image_steps, "_model", lambda kind: (
        lambda imgs: [np.ones(8, np.float32) for _ in imgs], "fake", "fake_v1"))

    import signal
    old = signal.getsignal(signal.SIGINT)
    try:
        assert cli.main(["index"]) == 0
    finally:
        signal.signal(signal.SIGINT, old)
    assert con.execute("SELECT COUNT(*) FROM photos WHERE place_done=1 AND text_done=1").fetchone()[0] == 4
    assert "0 people from 0 faces" in capsys.readouterr().out
