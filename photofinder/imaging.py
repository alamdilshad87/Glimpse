"""Open images (JPG/PNG/WebP/HEIC/RAW), fix rotation, read EXIF, make thumbnails."""
from __future__ import annotations

import io
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import numpy as np
from PIL import Image, ImageOps

from . import config

Image.MAX_IMAGE_PIXELS = 300_000_000

try:
    import pillow_heif

    pillow_heif.register_heif_opener()
except Exception:  # pragma: no cover
    pillow_heif = None


ANIMATABLE_FORMATS = {"GIF", "PNG", "WEBP"}


class SkipImage(Exception):
    """Not a real photo (too small, animated, ...)."""


@dataclass
class Decoded:
    rgb: np.ndarray            # working copy, RGB uint8, long side <= WORK_MAX_SIDE
    scale: float               # working px / original px
    width: int                 # original size after rotation
    height: int
    taken_at: str | None = None
    gps_lat: float | None = None
    gps_lon: float | None = None
    camera: str | None = None
    thumb_webp: bytes = field(default=b"", repr=False)


def _open_raw(data: bytes) -> Image.Image:
    import rawpy

    with rawpy.imread(io.BytesIO(data)) as raw:
        try:
            th = raw.extract_thumb()
            if th.format == rawpy.ThumbFormat.JPEG:
                return Image.open(io.BytesIO(th.data))
            return Image.fromarray(th.data)
        except (rawpy.LibRawNoThumbnailError, rawpy.LibRawUnsupportedThumbnailError):
            return Image.fromarray(raw.postprocess(half_size=True, use_camera_wb=True))


def open_image(data: bytes, ext: str, draft_to: int | None = None) -> Image.Image:
    ext = ext.lower()
    if ext in config.RAW_EXTS:
        img = _open_raw(data)
    else:
        img = Image.open(io.BytesIO(data))
        # Only GIF / PNG (APNG) / WebP can be animated stickers. Phone JPEGs are often MPO
        # (a photo plus small extra pictures) and HEIC can hold several images: both are photos.
        if (img.format in ANIMATABLE_FORMATS and getattr(img, "is_animated", False)
                and getattr(img, "n_frames", 1) > 1):
            raise SkipImage("animated image")
        if draft_to and img.format in ("JPEG", "MPO"):
            img.draft("RGB", (draft_to, draft_to))
    return img


def _ratio(v) -> float:
    try:
        return float(v)
    except (TypeError, ZeroDivisionError, ValueError):
        return float(v[0]) / float(v[1])


def _gps(exif) -> tuple[float | None, float | None]:
    try:
        g = exif.get_ifd(0x8825)
        if not g or 2 not in g or 4 not in g:
            return None, None

        def dms(v):
            return _ratio(v[0]) + _ratio(v[1]) / 60 + _ratio(v[2]) / 3600

        lat, lon = dms(g[2]), dms(g[4])
        if g.get(1) in ("S", b"S"):
            lat = -lat
        if g.get(3) in ("W", b"W"):
            lon = -lon
        if lat == 0 and lon == 0:
            return None, None
        return round(lat, 7), round(lon, 7)
    except Exception:
        return None, None


def read_exif(img: Image.Image) -> tuple[str | None, float | None, float | None, str | None]:
    try:
        exif = img.getexif()
    except Exception:
        return None, None, None, None
    taken = None
    try:
        sub = exif.get_ifd(0x8769)
        raw = sub.get(36867) or sub.get(36868) or exif.get(306)
        if raw:
            taken = datetime.strptime(str(raw).strip()[:19], "%Y:%m:%d %H:%M:%S").isoformat()
    except Exception:
        taken = None
    cam = None
    make, model = exif.get(271), exif.get(272)
    if model:
        cam = str(model).strip()
        if make and not cam.lower().startswith(str(make).strip().lower().split()[0]):
            cam = f"{str(make).strip()} {cam}"
    lat, lon = _gps(exif)
    return taken, lat, lon, cam


def decode(data: bytes, ext: str, file_mtime: float | None = None) -> Decoded:
    """Full decode used by the indexer. Raises SkipImage for non-photos."""
    img = open_image(data, ext, draft_to=config.WORK_MAX_SIDE)
    taken, lat, lon, cam = read_exif(img)
    img = ImageOps.exif_transpose(img)
    img = img.convert("RGB")
    full_w, full_h = _original_size(data, ext, img.size)
    if min(full_w, full_h) < config.MIN_SHORT_SIDE:
        raise SkipImage(f"too small ({full_w}x{full_h})")
    w, h = img.size
    s = min(1.0, config.WORK_MAX_SIDE / max(w, h))
    if s < 1.0:
        img = img.resize((round(w * s), round(h * s)), Image.Resampling.LANCZOS)
    scale = img.size[0] / full_w
    thumb = img.copy()
    thumb.thumbnail((config.THUMB_SIDE, config.THUMB_SIDE), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    thumb.save(buf, "WEBP", quality=78, method=4)
    if taken is None and file_mtime:
        taken = datetime.fromtimestamp(file_mtime).isoformat(timespec="seconds")
    return Decoded(
        rgb=np.asarray(img), scale=scale, width=full_w, height=full_h,
        taken_at=taken, gps_lat=lat, gps_lon=lon, camera=cam, thumb_webp=buf.getvalue(),
    )


def _original_size(data: bytes, ext: str, decoded_size: tuple[int, int]) -> tuple[int, int]:
    """Size of the original after rotation (draft mode shrinks decoded size)."""
    if ext.lower() in config.RAW_EXTS:
        return decoded_size
    try:
        im = Image.open(io.BytesIO(data))
        w, h = im.size
        o = im.getexif().get(0x0112, 1)
        if o in (5, 6, 7, 8):
            w, h = h, w
        # guard against odd headers: aspect must match what was decoded
        dw, dh = decoded_size
        if (w >= h) != (dw >= dh) and abs(w - h) > 2:
            return decoded_size
        return (w, h)
    except Exception:
        return decoded_size


def load_for_query(data: bytes, filename: str = "") -> np.ndarray:
    """Decode an uploaded query photo into an RGB working array."""
    ext = Path(filename).suffix.lower() or ".jpg"
    img = open_image(data, ext if ext in config.ALL_EXTS else ".jpg", draft_to=config.WORK_MAX_SIDE)
    img = ImageOps.exif_transpose(img).convert("RGB")
    w, h = img.size
    s = min(1.0, config.WORK_MAX_SIDE / max(w, h))
    if s < 1.0:
        img = img.resize((round(w * s), round(h * s)), Image.Resampling.LANCZOS)
    return np.asarray(img)


def query_gps(data: bytes, filename: str = "") -> tuple[float, float] | None:
    """GPS location stored in an uploaded photo, if any."""
    try:
        ext = Path(filename).suffix.lower() or ".jpg"
        img = open_image(data, ext if ext in config.ALL_EXTS else ".jpg")
        _, lat, lon, _ = read_exif(img)
        return (lat, lon) if lat is not None else None
    except Exception:
        return None


def thumb_like(rgb: np.ndarray) -> np.ndarray:
    """Shrink like the stored thumbnails, so query and index are prepared the same way."""
    im = Image.fromarray(rgb)
    im.thumbnail((config.THUMB_SIDE, config.THUMB_SIDE), Image.Resampling.LANCZOS)
    return np.asarray(im)


def to_webp(rgb: np.ndarray, side: int, quality: int = 80) -> bytes:
    im = Image.fromarray(rgb)
    im.thumbnail((side, side), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, "WEBP", quality=quality)
    return buf.getvalue()


def to_jpeg(data: bytes, ext: str, max_side: int = 2400) -> bytes:
    """Viewable JPEG of any supported file (for the big preview)."""
    img = open_image(data, ext, draft_to=max_side)
    img = ImageOps.exif_transpose(img).convert("RGB")
    img.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=88)
    return buf.getvalue()
