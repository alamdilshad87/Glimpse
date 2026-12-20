"""DINOv2 small: 'same building / same place' fingerprint (384 numbers per photo)."""
from __future__ import annotations

import numpy as np

from .. import config
from .runtime import ImageModelRunner, preprocess

MODEL_VERSION = "dinov2_small_cls_v1"
MEAN, STD = (0.485, 0.456, 0.406), (0.229, 0.224, 0.225)


class PlaceModel:
    def __init__(self):
        if not config.PLACE_MODEL.exists():
            raise FileNotFoundError("Place model missing. Run:  .venv\\Scripts\\python scripts\\download_models.py place")
        self.runner = ImageModelRunner(config.PLACE_MODEL, output="last_hidden_state")  # CLS token = [:, 0]

    def embed(self, rgb_images: list[np.ndarray]) -> np.ndarray:
        if not rgb_images:
            return np.zeros((0, 384), np.float32)
        e = self.runner(preprocess(rgb_images, 224, 256, MEAN, STD))[:, 0, :].astype(np.float32)
        return e / np.linalg.norm(e, axis=1, keepdims=True).clip(1e-9)


_m: PlaceModel | None = None


def get_model() -> PlaceModel:
    global _m
    if _m is None:
        _m = PlaceModel()
    return _m
