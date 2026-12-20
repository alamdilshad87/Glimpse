"""One-time model download. This is the ONLY part of PhotoFinder that uses the internet.

  faces  InsightFace buffalo_l (non-commercial licence, personal use OK)
           det_10g.onnx    face detector (SCRFD)
           w600k_r50.onnx  ArcFace face fingerprint
  place  DINOv2 small (Apache-2.0), ONNX export by onnx-community        ~89 MB
  text   CLIP ViT-B/32 (MIT), ONNX export by Xenova: image + text parts   ~608 MB

Usage:  python scripts/download_models.py            (everything missing)
        python scripts/download_models.py place text (only these)
"""
from __future__ import annotations

import hashlib
import shutil
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MODELS = ROOT / "models"

FACES_URL = "https://github.com/deepinsight/insightface/releases/download/v0.7/buffalo_l.zip"
FACES_NEEDED = ["det_10g.onnx", "w600k_r50.onnx"]
HF = "https://huggingface.co/{repo}/resolve/main/{path}"
FILES = {
    "place": [("onnx-community/dinov2-small", "onnx/model.onnx", "dinov2_small/model.onnx")],
    "text": [
        ("Xenova/clip-vit-base-patch32", "onnx/vision_model.onnx", "clip_b32/vision_model.onnx"),
        ("Xenova/clip-vit-base-patch32", "onnx/text_model.onnx", "clip_b32/text_model.onnx"),
        ("Xenova/clip-vit-base-patch32", "tokenizer.json", "clip_b32/tokenizer.json"),
    ],
}


def _progress(label):
    def cb(block, bsize, total):
        if total > 0:
            pct = min(100, block * bsize * 100 // total)
            sys.stdout.write(f"\r  {label} ... {pct:3d}%  of {total / 1e6:.0f} MB")
            sys.stdout.flush()
    return cb


def _report(p: Path):
    h = hashlib.sha256(p.read_bytes()).hexdigest()[:16]
    print(f"  {p.relative_to(MODELS)!s:34s} {p.stat().st_size / 1e6:7.1f} MB  sha256 {h}")


def get_faces() -> bool:
    out = MODELS / "buffalo_l"
    out.mkdir(parents=True, exist_ok=True)
    if all((out / n).exists() for n in FACES_NEEDED):
        print("faces: already present")
        return True
    with tempfile.TemporaryDirectory() as td:
        zpath = Path(td) / "buffalo_l.zip"
        urllib.request.urlretrieve(FACES_URL, zpath, _progress("buffalo_l.zip"))
        print()
        with zipfile.ZipFile(zpath) as zf:
            for info in zf.infolist():
                name = Path(info.filename).name
                if name in FACES_NEEDED:
                    with zf.open(info) as src, open(out / name, "wb") as dst:
                        shutil.copyfileobj(src, dst)
    ok = True
    for n in FACES_NEEDED:
        if (out / n).exists():
            _report(out / n)
        else:
            print(f"ERROR: {n} missing from download")
            ok = False
    return ok


def get_hf(kind: str) -> bool:
    for repo, path, dest in FILES[kind]:
        target = MODELS / dest
        if target.exists():
            print(f"{kind}: {dest} already present")
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        part = target.with_suffix(target.suffix + ".part")
        urllib.request.urlretrieve(HF.format(repo=repo, path=path), part, _progress(dest))
        print()
        part.replace(target)
        _report(target)
    return True


def main(argv: list[str]) -> int:
    kinds = argv or ["faces", "place", "text"]
    ok = True
    for k in kinds:
        if k == "faces":
            ok &= get_faces()
        elif k in FILES:
            ok &= get_hf(k)
        else:
            print(f"unknown model group: {k}")
            ok = False
    if ok:
        print("Done. PhotoFinder can now run fully offline.")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
