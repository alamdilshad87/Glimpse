"""Run an image model (fixed 3x224x224 input) on Intel GPU via OpenVINO, else CPU via ONNX Runtime."""
from __future__ import annotations

import numpy as np

from .. import config
from .faces import _session


class ImageModelRunner:
    BATCH = 8

    def __init__(self, path, output: str, size: int = 224):
        self.output = output
        self.size = size
        self.name = None
        want = config.FACE_DEVICE
        if want in ("auto", "gpu", "openvino-cpu"):
            try:
                import openvino as ov

                core = ov.Core()
                cache = config.MODELS_DIR / "ov_cache"
                cache.mkdir(parents=True, exist_ok=True)
                core.set_property({"CACHE_DIR": str(cache)})
                devs = core.available_devices
                order = {"auto": ["GPU", "CPU"], "gpu": ["GPU"], "openvino-cpu": ["CPU"]}[want]
                for d in order:
                    if d not in devs:
                        continue
                    try:
                        def comp(b):
                            m = core.read_model(str(path))
                            m.reshape({m.inputs[0]: [b, 3, size, size]})
                            return core.compile_model(m, d, {"PERFORMANCE_HINT": "LATENCY"})
                        self._ov1, self._ovN = comp(1), comp(self.BATCH)
                        self._ov_out = [o for o in self._ov1.outputs if output in o.get_names()][0].get_any_name()
                        self.name = f"openvino-{d.lower()}"
                        break
                    except Exception:
                        continue
            except ImportError:
                pass
        if self.name is None:
            self._ort = _session(path)
            self._ort_in = self._ort.get_inputs()[0].name
            self.name = "onnxruntime-cpu"

    def __call__(self, x: np.ndarray) -> np.ndarray:
        """x: N x 3 x size x size float32 -> N x D float32 (not normalised)."""
        x = np.ascontiguousarray(x, np.float32)
        if self.name == "onnxruntime-cpu":
            return np.concatenate([self._ort.run([self.output], {self._ort_in: x[i:i + 32]})[0]
                                   for i in range(0, len(x), 32)])
        out, B = [], self.BATCH
        for i in range(0, len(x), B):
            chunk = x[i:i + B]
            if len(chunk) == B:
                out.append(self._ovN(chunk)[self._ov_out])
            elif len(chunk) <= 2:
                out.extend(self._ov1(c[None])[self._ov_out] for c in chunk)
            else:
                pad = np.zeros((B, *chunk.shape[1:]), np.float32)
                pad[:len(chunk)] = chunk
                out.append(self._ovN(pad)[self._ov_out][:len(chunk)])
        return np.concatenate(out)


def preprocess(rgb_images: list[np.ndarray], size: int, resize_short: int, mean, std) -> np.ndarray:
    """Resize shortest side (bicubic), centre-crop, normalise -> N x 3 x size x size."""
    from PIL import Image

    out = np.empty((len(rgb_images), 3, size, size), np.float32)
    m = np.array(mean, np.float32)[:, None, None]
    s = np.array(std, np.float32)[:, None, None]
    for i, rgb in enumerate(rgb_images):
        im = Image.fromarray(rgb)
        w, h = im.size
        k = resize_short / min(w, h)
        im = im.resize((max(size, round(w * k)), max(size, round(h * k))), Image.Resampling.BICUBIC)
        w, h = im.size
        l, t = (w - size) // 2, (h - size) // 2
        im = im.crop((l, t, l + size, t + size))
        a = np.asarray(im, np.float32).transpose(2, 0, 1) / 255.0
        out[i] = (a - m) / s
    return out
