"""CLIP ViT-B/32: photo and words in the same 512-number space (English)."""
from __future__ import annotations

import numpy as np

from .. import config
from .faces import _session
from .runtime import ImageModelRunner, preprocess

MODEL_VERSION = "clip_vit_b32_v1"
MEAN = (0.48145466, 0.4578275, 0.40821073)
STD = (0.26862954, 0.26130258, 0.27577711)


class TextModel:
    def __init__(self, need_vision: bool = True):
        for p in (config.CLIP_VISION_MODEL, config.CLIP_TEXT_MODEL, config.CLIP_TOKENIZER):
            if not p.exists():
                raise FileNotFoundError("Text model missing. Run:  .venv\\Scripts\\python scripts\\download_models.py text")
        self.vision = ImageModelRunner(config.CLIP_VISION_MODEL, output="image_embeds") if need_vision else None
        self._text = None
        self._tok = None

    def embed_images(self, rgb_images: list[np.ndarray]) -> np.ndarray:
        if not rgb_images:
            return np.zeros((0, 512), np.float32)
        e = self.vision(preprocess(rgb_images, 224, 224, MEAN, STD)).astype(np.float32)
        return e / np.linalg.norm(e, axis=1, keepdims=True).clip(1e-9)

    def embed_text(self, text: str) -> np.ndarray:
        if self._text is None:
            from tokenizers import Tokenizer

            self._tok = Tokenizer.from_file(str(config.CLIP_TOKENIZER))
            self._text = _session(config.CLIP_TEXT_MODEL)
            self._text_inputs = [i.name for i in self._text.get_inputs()]
        ids = self._tok.encode(text.lower().strip()).ids[:77]
        feed = {"input_ids": np.array([ids], np.int64)}
        if "attention_mask" in self._text_inputs:
            feed["attention_mask"] = np.ones_like(feed["input_ids"])
        e = self._text.run(["text_embeds"], feed)[0][0].astype(np.float32)
        return e / max(1e-9, float(np.linalg.norm(e)))


_m: TextModel | None = None


def get_model(need_vision: bool = True) -> TextModel:
    global _m
    if _m is None or (need_vision and _m.vision is None):
        _m = TextModel(need_vision=need_vision)
    return _m
