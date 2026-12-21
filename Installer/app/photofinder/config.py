"""Paths, thresholds and settings. Everything Glimpse creates lives in DATA_DIR."""
from __future__ import annotations

import os
from pathlib import Path

# Offline mode for any library that might try to phone home. Set before other imports.
for _k in ("HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE", "HF_DATASETS_OFFLINE"):
    os.environ.setdefault(_k, "1")
os.environ.setdefault("DO_NOT_TRACK", "1")

import sys

ROOT = Path(__file__).resolve().parent.parent
# The installed app (Glimpse.exe) keeps everything in the user's own AppData,
# never next to the program (Program Files is read-only) and never in a photo folder.
FROZEN = bool(getattr(sys, "frozen", False))
_LOCAL = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
# Builds before the rename used %LOCALAPPDATA%\PhotoFinder: keep using it if it is there.
_home_default = _LOCAL / "Glimpse"
if not _home_default.exists() and (_LOCAL / "PhotoFinder").exists():
    _home_default = _LOCAL / "PhotoFinder"
APP_HOME = Path(os.environ.get("PHOTOFINDER_HOME") or _home_default)
_default_base = APP_HOME if (FROZEN or os.environ.get("PHOTOFINDER_HOME")) else ROOT
DATA_DIR = Path(os.environ.get("PHOTOFINDER_DATA", _default_base / "data"))
MODELS_DIR = Path(os.environ.get("PHOTOFINDER_MODELS", _default_base / "models"))

DB_PATH = DATA_DIR / "photofinder.db"
THUMBS_DIR = DATA_DIR / "thumbs"
FACETHUMBS_DIR = DATA_DIR / "facethumbs"
VECTORS_DIR = DATA_DIR / "vectors"
LOGS_DIR = DATA_DIR / "logs"

FACE_DET_MODEL = MODELS_DIR / "buffalo_l" / "det_10g.onnx"
FACE_REC_MODEL = MODELS_DIR / "buffalo_l" / "w600k_r50.onnx"
PLACE_MODEL = MODELS_DIR / "dinov2_small" / "model.onnx"
CLIP_VISION_MODEL = MODELS_DIR / "clip_b32" / "vision_model.onnx"
CLIP_TEXT_MODEL = MODELS_DIR / "clip_b32" / "text_model.onnx"
CLIP_TOKENIZER = MODELS_DIR / "clip_b32" / "tokenizer.json"

# ---- place search ----
GPS_NEAR_M = 200        # within this distance: bonus
GPS_NEAR_BONUS = 0.10
GPS_FAR_KM = 50         # further than this: small penalty
GPS_FAR_PENALTY = 0.05

# ---- what counts as a photo ----
PHOTO_EXTS = {".jpg", ".jpeg", ".png", ".webp"}
HEIC_EXTS = {".heic", ".heif"}
RAW_EXTS = {".cr2", ".cr3", ".nef", ".arw", ".dng", ".orf", ".rw2", ".raf"}
ALL_EXTS = PHOTO_EXTS | HEIC_EXTS | RAW_EXTS
SKIP_DIRS = {"$recycle.bin", "system volume information", "$windows.~bt", "found.000"}
MIN_FILE_BYTES = 20 * 1024
MIN_SHORT_SIDE = 200

# ---- image sizes ----
WORK_MAX_SIDE = 1600   # working copy (face crops come from this)
DET_SIZE = 640         # face detector input
THUMB_SIDE = 320
FACETHUMB_SIDE = 112

# ---- faces ----
DET_SCORE_MIN = 0.60
FACE_MIN_PX = 40       # face width in pixels on the original image scale

# ---- search bands (cosine similarity; slider moves these in the page) ----
SURE_DEFAULT = 0.50
MAYBE_GAP = 0.12       # maybe = sure - gap
RESULT_FLOOR = 0.25    # nothing below this is ever returned

# ---- indexer ----
BATCH_SIZE = 200
DECODE_WORKERS = 3
QUEUE_SIZE = 16
ORT_THREADS = int(os.environ.get("PHOTOFINDER_THREADS", "4"))
# face engine: auto (Intel GPU via OpenVINO if available, else CPU) | gpu | openvino-cpu | cpu
FACE_DEVICE = os.environ.get("PHOTOFINDER_DEVICE", "auto").lower()

HOST = "127.0.0.1"     # never listen on the network
PORT = 8000
APP_PORT = 8765      # the installed app (keeps clear of the command-line page)


def ensure_dirs() -> None:
    for d in (DATA_DIR, THUMBS_DIR, FACETHUMBS_DIR, VECTORS_DIR, LOGS_DIR):
        d.mkdir(parents=True, exist_ok=True)
