"""First-run AI model download for the installed app, with progress for the page.

This is the ONLY time Glimpse uses the internet. Every file is checked against a
fixed SHA-256, so a changed or tampered download is refused instead of used.

  faces  InsightFace buffalo_l (non-commercial licence, personal use OK)
  place  DINOv2 small (Apache-2.0)
  text   CLIP ViT-B/32 (MIT)
"""
from __future__ import annotations

import hashlib
import shutil
import socket
import tempfile
import threading
import urllib.request
import zipfile
from pathlib import Path

from . import config

# Many home networks advertise IPv6 that doesn't actually work; Python then waits
# ~20 s for it to time out before every download. Try IPv4 addresses first
# (IPv6 stays as a fallback).
_orig_getaddrinfo = socket.getaddrinfo


def _ipv4_first(*args, **kwargs):
    res = _orig_getaddrinfo(*args, **kwargs)
    return sorted(res, key=lambda r: r[0] != socket.AF_INET)


socket.getaddrinfo = _ipv4_first


def _quick_connect(address, timeout=socket._GLOBAL_DEFAULT_TIMEOUT, source_address=None, **kw):
    """Like socket.create_connection, but gives up on an unreachable server address
    after 5 s and tries the next one (instead of waiting ~21 s on each)."""
    host, port = address
    err = None
    for af, st, pr, _, sa in socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM):
        s = socket.socket(af, st, pr)
        try:
            s.settimeout(5)
            if source_address:
                s.bind(source_address)
            s.connect(sa)
            s.settimeout(None if timeout is socket._GLOBAL_DEFAULT_TIMEOUT else timeout)
            return s
        except OSError as e:
            err = e
            s.close()
    raise err or OSError(f"cannot connect to {host}")


socket.create_connection = _quick_connect

HF = "https://huggingface.co/{repo}/resolve/main/{path}"
FACES_ZIP = "https://github.com/deepinsight/insightface/releases/download/v0.7/buffalo_l.zip"
FACES_ZIP_MB = 288

# dest (inside MODELS_DIR) -> (size in bytes, sha256)
PINNED = {
    "buffalo_l/det_10g.onnx": (16923827, "5838f7fe053675b1c7a08b633df49e7af5495cee0493c7dcf6697200b85b5b91"),
    "buffalo_l/w600k_r50.onnx": (174383860, "4c06341c33c2ca1f86781dab0e829f88ad5b64be9fba56e56bc9ebdefc619e43"),
    "dinov2_small/model.onnx": (88532934, "f22797eabf810a75e41de68d378541ebea372122b25c4ce3ef25ff618250c20a"),
    "clip_b32/vision_model.onnx": (351685709, "fd6e1402a588279d1723c7534d4bcba5bc0b14b47dfab0e46f8c47b8270d7d40"),
    "clip_b32/text_model.onnx": (254058553, "3f6571f5bad13a97c469c1622e1cfc4d9aef78b79fdbfcff804ca357bfada8cc"),
    "clip_b32/tokenizer.json": (2224119, "f7f3b7af117d467b58374797691a6438d3e6b9e9cef800dfd5dced7f697a90cd"),
}
GROUPS = {
    "faces": ["buffalo_l/det_10g.onnx", "buffalo_l/w600k_r50.onnx"],
    "place": ["dinov2_small/model.onnx"],
    "text": ["clip_b32/vision_model.onnx", "clip_b32/text_model.onnx", "clip_b32/tokenizer.json"],
}
HF_SRC = {
    "dinov2_small/model.onnx": ("onnx-community/dinov2-small", "onnx/model.onnx"),
    "clip_b32/vision_model.onnx": ("Xenova/clip-vit-base-patch32", "onnx/vision_model.onnx"),
    "clip_b32/text_model.onnx": ("Xenova/clip-vit-base-patch32", "onnx/text_model.onnx"),
    "clip_b32/tokenizer.json": ("Xenova/clip-vit-base-patch32", "tokenizer.json"),
}
LABELS = {"faces": "Face recognition", "place": "Place search", "text": "Word search"}


class Cancelled(Exception):
    pass


def present(group: str) -> bool:
    return all((config.MODELS_DIR / d).is_file() for d in GROUPS[group])


def _sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def _verify(p: Path, dest: str) -> None:
    size, sha = PINNED[dest]
    if p.stat().st_size != size or _sha256(p) != sha:
        raise ValueError(f"{dest}: the downloaded file is not the expected one (checksum mismatch)")


class Downloader:
    def __init__(self):
        self.state = {"running": False, "group": None, "label": None, "done_bytes": 0,
                      "total_bytes": 0, "error": None, "finished": False}
        self._lock = threading.Lock()
        self._cancel = threading.Event()

    def snapshot(self) -> dict:
        s = dict(self.state)
        s["groups"] = {g: present(g) for g in GROUPS}
        s["need_mb"] = round(self.bytes_needed() / 1e6)
        s["group_mb"] = {g: round((FACES_ZIP_MB * 1_000_000 if g == "faces" else sum(PINNED[d][0] for d in GROUPS[g])) / 1e6)
                         for g in GROUPS}
        return s

    def bytes_needed(self) -> int:
        n = 0
        for g in GROUPS:
            if present(g):
                continue
            n += FACES_ZIP_MB * 1_000_000 if g == "faces" else sum(PINNED[d][0] for d in GROUPS[g])
        return n

    def start(self) -> bool:
        with self._lock:
            if self.state["running"]:
                return False
            self._cancel.clear()
            self.state.update(running=True, error=None, finished=False, done_bytes=0,
                              total_bytes=self.bytes_needed())
        threading.Thread(target=self._run, daemon=True, name="model-download").start()
        return True

    def cancel(self) -> None:
        self._cancel.set()

    # ---------------------------------------------------------------- work
    def _fetch(self, url: str, out: Path) -> None:
        req = urllib.request.Request(url, headers={"User-Agent": "Glimpse"})
        with urllib.request.urlopen(req, timeout=60) as r, open(out, "wb") as f:
            while True:
                if self._cancel.is_set():
                    raise Cancelled()
                b = r.read(1 << 18)
                if not b:
                    break
                f.write(b)
                self.state["done_bytes"] += len(b)

    def _run(self) -> None:
        try:
            config.MODELS_DIR.mkdir(parents=True, exist_ok=True)
            for g in ("faces", "place", "text"):
                if present(g):
                    continue
                self.state.update(group=g, label=LABELS[g])
                if g == "faces":
                    self._get_faces()
                else:
                    for d in GROUPS[g]:
                        if (config.MODELS_DIR / d).is_file():
                            continue
                        repo, path = HF_SRC[d]
                        target = config.MODELS_DIR / d
                        target.parent.mkdir(parents=True, exist_ok=True)
                        part = target.with_name(target.name + ".part")
                        try:
                            self._fetch(HF.format(repo=repo, path=path), part)
                            _verify(part, d)
                            part.replace(target)
                        finally:
                            part.unlink(missing_ok=True)
            self.state["finished"] = True
        except Cancelled:
            self.state["error"] = "Download cancelled."
        except Exception as e:
            self.state["error"] = (f"Download failed: {e}. Check the internet connection and try again "
                                   "(finished parts are kept).")
        finally:
            self.state.update(running=False, group=None, label=None)

    def _get_faces(self) -> None:
        out = config.MODELS_DIR / "buffalo_l"
        out.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=config.MODELS_DIR) as td:
            z = Path(td) / "buffalo_l.zip"
            self._fetch(FACES_ZIP, z)
            with zipfile.ZipFile(z) as zf:
                for info in zf.infolist():
                    name = Path(info.filename).name
                    dest = f"buffalo_l/{name}"
                    if dest in GROUPS["faces"]:
                        tmp = Path(td) / name
                        with zf.open(info) as src, open(tmp, "wb") as dst:
                            shutil.copyfileobj(src, dst)
                        _verify(tmp, dest)
                        shutil.move(str(tmp), out / name)
        if not present("faces"):
            raise ValueError("the face model files were not in the download")


downloader = Downloader()
