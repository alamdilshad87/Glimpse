"""Local search page. Listens on 127.0.0.1 only; loads nothing from the internet."""
from __future__ import annotations

import base64
import subprocess
import threading
import time
from pathlib import Path

import numpy as np
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .. import config, db, export, imaging, safe_fs
from ..drives import find_letter
from ..search.group import group_scores
from ..search.images import place_index, place_scores, text_index, text_scores
from ..search.person import person_scores
from ..search.vectors import face_index

STATIC = Path(__file__).parent / "static"
app = FastAPI(title="Glimpse", docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.middleware("http")
async def _local_only(request, call_next):
    """Only this PC's own Glimpse window may talk to the server: refuse other
    host names (DNS-rebinding) and requests sent by other websites (Origin check)."""
    host = request.headers.get("host") or ""
    if host.rsplit(":", 1)[0] not in ("127.0.0.1", "localhost"):
        return Response("Forbidden", status_code=403)
    origin = request.headers.get("origin")
    if origin and origin.split("//", 1)[-1] != host:
        return Response("Forbidden", status_code=403)
    return await call_next(request)


@app.middleware("http")
async def _revalidate(request, call_next):
    """Photo ids are reused after a re-index and the page changes with upgrades, so the
    browser must always check with the server (unchanged files come back as 304, cheap)."""
    resp = await call_next(request)
    if request.url.path == "/" or request.url.path.startswith("/static/"):
        resp.headers["Cache-Control"] = "no-cache"
    return resp

_con = None
_con_lock = threading.Lock()


def con():
    global _con
    with _con_lock:
        if _con is None:
            config.ensure_dirs()
            _con = db.connect()
        return _con


def _drive_letters() -> dict[int, str | None]:
    return {r["id"]: find_letter(r["volume_serial"], r["last_letter"])
            for r in con().execute("SELECT id, volume_serial, last_letter FROM drives")}


def _photo_path(pid: int) -> Path:
    r = con().execute(
        "SELECT p.rel_path, d.volume_serial, d.last_letter FROM photos p JOIN drives d ON d.id=p.drive_id"
        " WHERE p.id=?", (pid,)).fetchone()
    if not r:
        raise HTTPException(404, "unknown photo")
    letter = find_letter(r["volume_serial"], r["last_letter"])
    if not letter:
        raise HTTPException(409, "The photo drive is not connected. Plug it in and try again.")
    return Path(letter + "\\") / r["rel_path"]


def _emb_list(v: np.ndarray) -> list[float]:
    return [round(float(x), 6) for x in v]


# ---------------- pages ----------------

@app.get("/", response_class=HTMLResponse)
def index():
    return (STATIC / "index.html").read_text(encoding="utf-8")


@app.get("/api/status")
def status():
    c = con()
    counts = {r["status"]: r["n"] for r in c.execute("SELECT status, COUNT(*) n FROM photos GROUP BY status")}
    letters = _drive_letters()
    srcs = [{"id": s["id"], "label": s["volume_label"], "root": s["root_rel"],
             "connected": letters.get(s["drive_id"]) is not None, "letter": letters.get(s["drive_id"])}
            for s in db.list_sources(c)]
    nf = c.execute("SELECT COUNT(*) FROM faces").fetchone()[0]
    from ..indexer.image_steps import models_present
    steps = {k: {"done": c.execute(f"SELECT COUNT(*) FROM photos WHERE status='done' AND {k}_done=1").fetchone()[0],
                 "models": models_present(k)} for k in ("place", "text")}
    return {"photos": counts, "faces": nf, "sources": srcs, "steps": steps,
            "sure_default": config.SURE_DEFAULT, "maybe_gap": config.MAYBE_GAP, "floor": config.RESULT_FLOOR}


# ---------------- query photo -> faces ----------------

@app.post("/api/query-faces")
async def query_faces(file: UploadFile = File(...)):
    data = await file.read()
    try:
        rgb = imaging.load_for_query(data, file.filename or "")
    except Exception as e:
        raise HTTPException(400, f"Could not open that image: {e}")
    from ..models.faces import get_model

    t = time.time()
    faces = get_model().analyze(rgb, min_score=0.5)
    out = []
    for i, f in enumerate(faces):
        crop = base64.b64encode(imaging.to_webp(f.crop, 112)).decode()
        out.append({"idx": i, "score": round(f.score, 3), "width": round(f.width),
                    "crop": f"data:image/webp;base64,{crop}", "emb": _emb_list(f.emb)})
    return {"faces": out, "took_ms": int((time.time() - t) * 1000)}


class PersonQuery(BaseModel):
    refs: list[list[float]]


def _with_meta(c, hits: list[dict]) -> list[dict]:
    """Add path/date/drive info to hits [{id, score, ...}]; drop photos that are missing."""
    ids = [h["id"] for h in hits]
    meta = {}
    for i in range(0, len(ids), 900):
        chunk = ids[i:i + 900]
        for r in c.execute(
            f"SELECT id, drive_id, rel_path, taken_at, n_faces, quick_hash, gps_lat, size_bytes, width, height FROM photos"
            f" WHERE status='done' AND id IN ({','.join('?' * len(chunk))})", chunk):
            meta[r["id"]] = r
    letters = _drive_letters()
    gen = db.get_setting(c, "generation", "0")
    res = []
    for h in hits:
        m = meta.get(h["id"])
        if not m:
            continue  # missing / re-indexing
        res.append({**h, "path": m["rel_path"], "taken_at": m["taken_at"], "n_faces": m["n_faces"],
                    "v": f"{gen}{(m['quick_hash'] or '')[:8]}", "has_gps": m["gps_lat"] is not None,
                    "size_bytes": m["size_bytes"], "width": m["width"], "height": m["height"],
                    "connected": letters.get(m["drive_id"]) is not None})
    return res


@app.post("/api/search/person")
def search_person(q: PersonQuery):
    t = time.time()
    c = con()
    idx = face_index.refresh(c)
    hits = person_scores(idx, np.array(q.refs, np.float32))
    res = _with_meta(c, [{"id": p, "score": round(s, 4), "face_id": f} for p, s, f in hits])
    return {"results": res, "searched_faces": int(len(idx.emb)), "took_ms": int((time.time() - t) * 1000)}


class GroupQuery(BaseModel):
    people: list[list[list[float]]]   # one list of reference fingerprints per person
    mode: str = "all"                 # "all" = together, "any" = at least one


@app.post("/api/search/group")
def search_group(q: GroupQuery):
    if not q.people or any(not p for p in q.people):
        raise HTTPException(400, "each ticked person needs at least one face")
    if q.mode not in ("all", "any"):
        raise HTTPException(400, "mode must be 'all' or 'any'")
    t = time.time()
    c = con()
    idx = face_index.refresh(c)
    hits = group_scores(idx, [np.array(p, np.float32) for p in q.people], q.mode)
    res = _with_meta(c, [{"id": h["photo_id"], "score": round(h["score"], 4),
                          "per_person": [None if s is None else round(s, 4) for s in h["per_person"]]}
                         for h in hits])
    return {"results": res, "searched_faces": int(len(idx.emb)), "took_ms": int((time.time() - t) * 1000)}


@app.post("/api/search/place")
async def search_place(file: UploadFile = File(...), box: str = Form("")):
    """Same building / place. box = 'x1,y1,x2,y2' as fractions (0..1) of the photo to focus on."""
    data = await file.read()
    try:
        rgb = imaging.load_for_query(data, file.filename or "")
    except Exception as e:
        raise HTTPException(400, f"Could not open that image: {e}")
    if box:
        try:
            x1, y1, x2, y2 = (float(v) for v in box.split(","))
            h, w = rgb.shape[:2]
            X1, X2 = sorted((int(x1 * w), int(x2 * w)))
            Y1, Y2 = sorted((int(y1 * h), int(y2 * h)))
            if X2 - X1 >= 32 and Y2 - Y1 >= 32:
                rgb = rgb[Y1:Y2, X1:X2]
        except ValueError:
            raise HTTPException(400, "bad box")
    t = time.time()
    from ..models.place import get_model
    try:
        q = get_model().embed([imaging.thumb_like(rgb)])[0]
    except FileNotFoundError as e:
        raise HTTPException(409, str(e))
    gps = imaging.query_gps(data, file.filename or "")
    c = con()
    idx = place_index.refresh(c)
    res = _with_meta(c, place_scores(idx, q, gps, limit=2000))
    return {"results": res, "searched": int(len(idx.photo_ids)), "query_has_gps": gps is not None,
            "took_ms": int((time.time() - t) * 1000)}


class TextQuery(BaseModel):
    q: str


@app.post("/api/search/text")
def search_text(q: TextQuery):
    words = q.q.strip()
    if not words:
        raise HTTPException(400, "type some words")
    t = time.time()
    from ..models.text import get_model
    try:
        e = get_model(need_vision=False).embed_text(f"a photo of {words}")
    except FileNotFoundError as ex:
        raise HTTPException(409, str(ex))
    c = con()
    idx = text_index.refresh(c)
    res = _with_meta(c, text_scores(idx, e, limit=2000))
    return {"results": res, "searched": int(len(idx.photo_ids)), "took_ms": int((time.time() - t) * 1000)}


# ---------------- v5: people groups, duplicates, auto-update ----------------

from .autoupdate import updater  # noqa: E402

_grouping = {"running": False, "last": None}


@app.on_event("startup")
def _start_updater():
    updater.start()


@app.get("/api/update-status")
def update_status():
    return {**updater.state, "grouping": _grouping}


@app.post("/api/update-now")
def update_now():
    return {"started": updater.run_now(reason="you asked")}


@app.get("/api/clusters")
def clusters():
    c = con()
    rows = c.execute("SELECT id, name, size, n_photos, cover_face_id FROM clusters"
                     " ORDER BY name IS NULL, name COLLATE NOCASE, size DESC").fetchall()
    total = c.execute("SELECT COUNT(*) FROM faces").fetchone()[0]
    return {"clusters": [dict(r) for r in rows], "faces_total": total, "grouping": _grouping}


def _run_grouping():
    from ..people import group_faces
    try:
        _grouping["last"] = group_faces(db.connect())
    except Exception as e:
        _grouping["last"] = {"error": str(e)}
    finally:
        _grouping["running"] = False


@app.post("/api/group-faces")
def group_faces_now():
    if _grouping["running"]:
        return {"started": False}
    _grouping["running"] = True
    threading.Thread(target=_run_grouping, daemon=True).start()
    return {"started": True}


class NameReq(BaseModel):
    name: str | None = None


@app.post("/api/clusters/{cid}/name")
def name_cluster(cid: int, q: NameReq):
    from ..people import name_cluster as _name
    _name(con(), cid, q.name)
    return {"ok": True}


@app.get("/api/clusters/{cid}/refs")
def cluster_refs(cid: int):
    """Search references for a group (all groups sharing its name, if named)."""
    from ..people import representatives
    c = con()
    r = c.execute("SELECT name FROM clusters WHERE id=?", (cid,)).fetchone()
    if not r:
        raise HTTPException(404)
    ids = [x["id"] for x in c.execute("SELECT id FROM clusters WHERE name=?", (r["name"],))] if r["name"] else [cid]
    out = []
    for rep in representatives(c, ids, n=8):
        fp = config.FACETHUMBS_DIR / f"{rep['face_id']}.webp"
        crop = f"data:image/webp;base64,{base64.b64encode(fp.read_bytes()).decode()}" if fp.exists() else None
        out.append({"emb": _emb_list(rep["emb"]), "crop": crop})
    return {"name": r["name"], "refs": out}


@app.get("/api/duplicates")
def duplicates(near: float = 0.95):
    from ..search.duplicates import find_duplicates
    t = time.time()
    c = con()
    groups = find_duplicates(c, near=min(1.0, max(0.80, near)))
    ids = [i for g in groups for i in g["photo_ids"]]
    meta = {m["id"]: m for m in _with_meta(c, [{"id": i, "score": 1.0} for i in ids])}
    out = []
    for g in groups:
        photos = [meta[i] for i in g["photo_ids"] if i in meta]
        if len(photos) >= 2:
            out.append({**g, "photos": photos})
    return {"groups": out, "took_ms": int((time.time() - t) * 1000)}


class FaceOf(BaseModel):
    photo_id: int
    refs: list[list[float]]


@app.post("/api/face-of")
def face_of(q: FaceOf):
    """The face in a result photo that best matches the current references
    (used by 'Yes, this is them' to add it as an extra reference)."""
    rows = con().execute("SELECT id, emb FROM faces WHERE photo_id=?", (q.photo_id,)).fetchall()
    if not rows:
        raise HTTPException(404, "no face in that photo")
    embs = np.stack([db.blob_to_emb(r["emb"]) for r in rows])
    refs = np.array(q.refs, np.float32).reshape(-1, 512)
    best = int((embs @ refs.T).max(axis=1).argmax())
    fid = rows[best]["id"]
    fp = config.FACETHUMBS_DIR / f"{fid}.webp"
    crop = f"data:image/webp;base64,{base64.b64encode(fp.read_bytes()).decode()}" if fp.exists() else None
    return {"face_id": fid, "emb": _emb_list(embs[best]), "crop": crop}


# ---------------- images ----------------

@app.get("/thumb/{pid}")
def thumb(pid: int):
    p = config.THUMBS_DIR / f"{pid % 256:02x}/{(pid // 256) % 256:02x}/{pid}.webp"
    if not p.exists():
        raise HTTPException(404)
    return FileResponse(p, media_type="image/webp", headers={"Cache-Control": "no-cache"})


@app.get("/facethumb/{fid}")
def facethumb(fid: int):
    p = config.FACETHUMBS_DIR / f"{fid}.webp"
    if not p.exists():
        raise HTTPException(404)
    return FileResponse(p, media_type="image/webp", headers={"Cache-Control": "no-cache"})


@app.get("/photo/{pid}")
def photo(pid: int):
    path = _photo_path(pid)
    try:
        return Response(imaging.to_jpeg(safe_fs.read_bytes(path), path.suffix), media_type="image/jpeg")
    except FileNotFoundError:
        raise HTTPException(404, "file not found on the drive")


@app.get("/api/photo/{pid}")
def photo_info(pid: int):
    r = con().execute("SELECT * FROM photos WHERE id=?", (pid,)).fetchone()
    if not r:
        raise HTTPException(404)
    letter = _drive_letters().get(r["drive_id"])
    return {"id": pid, "rel_path": r["rel_path"], "full_path": f"{letter}\\{r['rel_path']}" if letter else None,
            "taken_at": r["taken_at"], "camera": r["camera"], "width": r["width"], "height": r["height"],
            "gps": [r["gps_lat"], r["gps_lon"]] if r["gps_lat"] is not None else None,
            "n_faces": r["n_faces"], "connected": letter is not None}


@app.post("/api/open-folder/{pid}")
def open_folder(pid: int):
    path = _photo_path(pid)
    subprocess.Popen(["explorer", "/select,", str(path)])
    return {"ok": True}


class PathReq(BaseModel):
    path: str


@app.post("/api/open-path")
def open_path(q: PathReq):
    """Open a folder (e.g. where photos were just copied) in Explorer. Folders only."""
    p = Path(q.path)
    if not p.is_absolute() or not p.is_dir():
        raise HTTPException(404, "That folder does not exist.")
    subprocess.Popen(["explorer", str(p.resolve())])
    return {"ok": True}


# ---------------- copy ----------------

@app.post("/api/pick-folder")
def pick_folder():
    import tkinter as tk
    from tkinter import filedialog

    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    folder = filedialog.askdirectory(title="Copy selected photos to which folder?", mustexist=False)
    root.destroy()
    return {"folder": str(Path(folder)) if folder else None}


class CopyReq(BaseModel):
    ids: list[int]
    dest: str
    keep_structure: bool = False


@app.post("/api/copy")
def copy(req: CopyReq):
    try:
        return export.copy_photos(con(), req.ids, req.dest, req.keep_structure)
    except ValueError as e:
        raise HTTPException(400, str(e))


# ---------------- saved people (named reference sets) ----------------

class RefItem(BaseModel):
    emb: list[float]
    crop: str | None = None


class PersonSave(BaseModel):
    name: str
    refs: list[RefItem]


@app.get("/api/people")
def people():
    rows = con().execute(
        "SELECT p.id, p.name, COUNT(r.id) n,"
        " (SELECT crop FROM person_refs x WHERE x.person_id=p.id ORDER BY x.id LIMIT 1) crop"
        " FROM people p LEFT JOIN person_refs r ON r.person_id=p.id"
        " GROUP BY p.id ORDER BY p.name COLLATE NOCASE").fetchall()
    return [{"id": r["id"], "name": r["name"], "n_refs": r["n"], "crop": r["crop"]} for r in rows]


@app.post("/api/people")
def save_person(q: PersonSave):
    name = q.name.strip()
    if not name or not q.refs:
        raise HTTPException(400, "name and at least one reference needed")
    c = con()
    with c:
        c.execute("INSERT OR IGNORE INTO people(name, created_at) VALUES (?,?)", (name, time.time()))
        pid = c.execute("SELECT id FROM people WHERE name=?", (name,)).fetchone()["id"]
        c.execute("DELETE FROM person_refs WHERE person_id=?", (pid,))
        for r in q.refs:
            c.execute("INSERT INTO person_refs(person_id, emb, crop, added_at) VALUES (?,?,?,?)",
                      (pid, db.emb_to_blob(np.array(r.emb, np.float32)), r.crop, time.time()))
    return {"id": pid, "name": name, "n_refs": len(q.refs)}


@app.get("/api/people/{pid}/refs")
def person_refs(pid: int):
    rows = con().execute("SELECT emb, crop FROM person_refs WHERE person_id=?", (pid,)).fetchall()
    return {"refs": [{"emb": _emb_list(db.blob_to_emb(r["emb"])), "crop": r["crop"]} for r in rows]}


@app.delete("/api/people/{pid}")
def delete_person(pid: int):
    c = con()
    with c:
        c.execute("DELETE FROM person_refs WHERE person_id=?", (pid,))
        c.execute("DELETE FROM people WHERE id=?", (pid,))
    return {"ok": True}


# ================ installed app: first-run setup, photo folders, scanning ================
import os  # noqa: E402
import sys  # noqa: E402

from ..scanjob import supervisor  # noqa: E402
from ..setup_models import downloader  # noqa: E402


@app.get("/api/ping")
def ping():
    return {"app": "photofinder", "pid": os.getpid()}


def _source_rows(c):
    letters = _drive_letters()
    out = []
    for s in db.list_sources(c):
        letter = letters.get(s["drive_id"])
        prefix = s["root_rel"].rstrip("\\")
        like = (prefix.replace("!", "!!").replace("%", "!%").replace("_", "!_") + "\\%") if prefix else "%"
        n = {r["status"]: r["n"] for r in c.execute(
            "SELECT status, COUNT(*) n FROM photos WHERE drive_id=? AND rel_path LIKE ? ESCAPE '!'"
            " GROUP BY status", (s["drive_id"], like))}
        shown = (letter + "\\" + s["root_rel"]) if letter else ("\\" + s["root_rel"])
        out.append({"id": s["id"], "label": s["volume_label"] or "Drive", "path": shown,
                    "connected": letter is not None, "done": n.get("done", 0),
                    "pending": n.get("pending", 0),
                    "skipped": n.get("skipped", 0) + n.get("error", 0)})
    return out


@app.get("/api/setup")
def setup_state():
    c = con()
    counts = {r["status"]: r["n"] for r in c.execute("SELECT status, COUNT(*) n FROM photos GROUP BY status")}
    return {"models": downloader.snapshot(), "sources": _source_rows(c), "photos": counts,
            "scan": supervisor.state, "data_dir": str(config.DATA_DIR)}


@app.post("/api/setup/download")
def setup_download():
    return {"started": downloader.start()}


@app.post("/api/setup/download/cancel")
def setup_download_cancel():
    downloader.cancel()
    return {"ok": True}


@app.get("/api/setup/suggest")
def setup_suggest():
    """Likely photo places for the first-run screen: the usual Pictures folders and the drives."""
    import ctypes
    import os
    import shutil

    known = {str(Path(s["path"])).lower() for s in _source_rows(con())}
    out = []
    home = Path(os.environ.get("USERPROFILE", str(Path.home())))
    cands = [("Pictures", home / "Pictures", "folder"), ("OneDrive Pictures", home / "OneDrive" / "Pictures", "cloud"),
             ("Camera Roll", home / "Pictures" / "Camera Roll", "folder"), ("Downloads", home / "Downloads", "folder")]
    for name, p, kind in cands:
        if p.is_dir():
            out.append({"name": name, "path": str(p), "kind": kind, "added": str(p).lower() in known})
    k32 = ctypes.windll.kernel32
    mask = k32.GetLogicalDrives()
    for i in range(26):
        if not mask & (1 << i):
            continue
        root = f"{chr(65 + i)}:\\"
        dtype = k32.GetDriveTypeW(root)
        if dtype not in (2, 3):  # removable, fixed
            continue
        label = ctypes.create_unicode_buffer(261)
        if not k32.GetVolumeInformationW(root, label, 261, None, None, None, None, 0):
            continue
        if root.lower() == os.environ.get("SystemDrive", "C:").lower() + "\\":
            continue  # the Windows drive holds the app itself; its Pictures folder is offered above
        try:
            du = shutil.disk_usage(root)
        except OSError:
            continue
        out.append({"name": label.value or ("USB drive" if dtype == 2 else "Local disk"), "path": root,
                    "kind": "usb" if dtype == 2 else "drive", "total": du.total, "free": du.free,
                    "system": root.lower() == os.environ.get("SystemDrive", "C:").lower() + "\\",
                    "added": root.lower() in known})
    return {"places": out}


@app.post("/api/sources/pick")
def pick_source():
    import tkinter as tk
    from tkinter import filedialog

    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    folder = filedialog.askdirectory(title="Choose a folder with photos", mustexist=True)
    root.destroy()
    return {"folder": str(Path(folder)) if folder else None}


def _inside(a: Path, b: Path) -> bool:
    try:
        a.relative_to(b)
        return True
    except ValueError:
        return False


@app.post("/api/sources")
def add_source(q: PathReq):
    from ..drives import split_root, volume_info

    raw = q.path.strip().strip('"')
    if raw.startswith("\\\\"):
        raise HTTPException(400, "Network folders (\\\\computer\\share) are not supported. "
                                 "Use a folder on this PC or a plugged-in drive.")
    p = Path(raw)
    if not p.is_absolute() or not p.is_dir():
        raise HTTPException(404, "That folder does not exist.")
    p = p.resolve()
    for own in (config.DATA_DIR.resolve(), config.APP_HOME.resolve()):
        if _inside(p, own) or _inside(own, p):
            raise HTTPException(400, "That folder contains Glimpse's own data. Choose a photo folder instead.")
    if getattr(sys, "frozen", False) and (_inside(p, Path(sys.executable).parent) or
                                           _inside(Path(sys.executable).parent, p)):
        raise HTTPException(400, "That is Glimpse's program folder. Choose a photo folder instead.")
    c = con()
    for s in _source_rows(c):
        if not s["connected"]:
            continue
        sp = Path(s["path"])
        if _inside(p, sp):
            raise HTTPException(409, f"Already included: it is inside {s['path']}.")
    try:
        serial, label = volume_info(p)
    except OSError:
        raise HTTPException(400, "Could not read that drive.")
    letter, rel = split_root(p)
    with _con_lock:
        did = db.upsert_drive(c, serial, label, letter)
        sid = db.add_source(c, did, rel)
        # a folder already added that sits inside the new one is now covered by it
        for s in db.list_sources(c):
            if s["id"] != sid and s["drive_id"] == did and rel and _inside(Path(s["root_rel"]), Path(rel)):
                c.execute("DELETE FROM sources WHERE id=?", (s["id"],))
            elif s["id"] != sid and s["drive_id"] == did and not rel:
                c.execute("DELETE FROM sources WHERE id=?", (s["id"],))
        c.commit()
    return {"id": sid, "sources": _source_rows(c)}


@app.delete("/api/sources/{sid}")
def remove_source(sid: int):
    """Forget a folder: removes what Glimpse stored about its photos. The photos
    themselves are never touched."""
    if supervisor.state["running"]:
        raise HTTPException(409, "Pause the scan first, then remove the folder.")
    c = con()
    src = c.execute("SELECT id, drive_id, root_rel FROM sources WHERE id=?", (sid,)).fetchone()
    if not src:
        raise HTTPException(404, "Unknown folder.")
    others = [s for s in db.list_sources(c) if s["id"] != sid and s["drive_id"] == src["drive_id"]]
    prefix = src["root_rel"].rstrip("\\")
    like = (prefix.replace("!", "!!").replace("%", "!%").replace("_", "!_") + "\\%") if prefix else "%"
    rows = c.execute("SELECT id, rel_path, thumb_path FROM photos WHERE drive_id=? AND rel_path LIKE ? ESCAPE '!'",
                     (src["drive_id"], like)).fetchall()

    def covered(rel: str) -> bool:
        return any(not o["root_rel"] or _inside(Path(rel), Path(o["root_rel"])) for o in others)

    gone = [r for r in rows if not covered(r["rel_path"])]
    files = []
    with _con_lock:
        for i in range(0, len(gone), 500):
            ids = [r["id"] for r in gone[i:i + 500]]
            ph = ",".join("?" * len(ids))
            files += [config.FACETHUMBS_DIR / f"{r['id']}.webp"
                      for r in c.execute(f"SELECT id FROM faces WHERE photo_id IN ({ph})", ids)]
            c.execute(f"DELETE FROM faces WHERE photo_id IN ({ph})", ids)
            c.execute(f"DELETE FROM image_embeddings WHERE photo_id IN ({ph})", ids)
            c.execute(f"DELETE FROM photos WHERE id IN ({ph})", ids)
        files += [config.THUMBS_DIR / r["thumb_path"] for r in gone if r["thumb_path"]]
        c.execute("DELETE FROM sources WHERE id=?", (sid,))
        c.commit()
    own = config.DATA_DIR.resolve()
    for f in files:
        try:
            if _inside(f.resolve(), own):  # only Glimpse's own thumbnails
                f.unlink(missing_ok=True)
        except OSError:
            pass
    if gone and not _grouping["running"]:
        _grouping["running"] = True
        threading.Thread(target=_run_grouping, daemon=True).start()
    return {"removed_photos": len(gone), "sources": _source_rows(c)}


@app.post("/api/scan/start")
def scan_start():
    if not downloader.snapshot()["groups"]["faces"]:
        raise HTTPException(409, "The face model is not downloaded yet.")
    if not db.list_sources(con()):
        raise HTTPException(409, "Add a photo folder first.")
    return {"started": supervisor.start("you asked")}


@app.post("/api/scan/pause")
def scan_pause():
    return {"pausing": supervisor.pause()}
