"""Face detection (SCRFD det_10g) + alignment + ArcFace (w600k_r50) with ONNX Runtime.

Uses the InsightFace buffalo_l model files directly, so the `insightface` package
(which needs C++ build tools on Windows) is not required.
"""
from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np
import onnxruntime as ort

from .. import config

# ArcFace 112x112 reference positions of: left eye, right eye, nose, left mouth, right mouth
ARCFACE_DST = np.array(
    [[38.2946, 51.6963], [73.5318, 51.5014], [56.0252, 71.7366],
     [41.5493, 92.3655], [70.7299, 92.2041]], dtype=np.float32,
)


@dataclass
class Face:
    box: np.ndarray        # x1,y1,x2,y2 in the coordinates of the image given to analyze()
    kps: np.ndarray        # 5x2
    score: float
    emb: np.ndarray | None = None   # 512, L2-normalised
    crop: np.ndarray | None = None  # aligned 112x112 RGB

    @property
    def width(self) -> float:
        return float(self.box[2] - self.box[0])


def _session(path) -> ort.InferenceSession:
    so = ort.SessionOptions()
    so.intra_op_num_threads = config.ORT_THREADS
    so.inter_op_num_threads = 1
    so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    so.log_severity_level = 3
    return ort.InferenceSession(str(path), sess_options=so, providers=["CPUExecutionProvider"])


class _OrtRunner:
    """ONNX Runtime on the CPU (always available)."""
    name = "onnxruntime-cpu"

    def __init__(self, det_path, rec_path):
        self.det = _session(det_path)
        self.rec = _session(rec_path)
        self.det_in = self.det.get_inputs()[0].name
        self.det_out = [o.name for o in self.det.get_outputs()]
        self.rec_in = self.rec.get_inputs()[0].name

    def run_det(self, blob):
        return self.det.run(self.det_out, {self.det_in: blob})

    def run_rec(self, x):
        return np.concatenate([self.rec.run(None, {self.rec_in: x[i:i + 32]})[0] for i in range(0, len(x), 32)])


class _OvRunner:
    """Intel OpenVINO (Intel UHD graphics 'GPU', or CPU). Fixed shapes for speed."""

    REC_BATCH = 8

    def __init__(self, det_path, rec_path, device):
        import openvino as ov

        core = ov.Core()
        cache = config.MODELS_DIR / "ov_cache"
        cache.mkdir(parents=True, exist_ok=True)
        core.set_property({"CACHE_DIR": str(cache)})
        hint = {"PERFORMANCE_HINT": "LATENCY"}

        def comp(path, shape):
            m = core.read_model(str(path))
            m.reshape({m.inputs[0]: shape})
            return core.compile_model(m, device, hint)

        self.det = comp(det_path, [1, 3, config.DET_SIZE, config.DET_SIZE])
        self.rec1 = comp(rec_path, [1, 3, 112, 112])
        self.recN = comp(rec_path, [self.REC_BATCH, 3, 112, 112])
        self.det_req = self.det.create_infer_request()
        self.name = f"openvino-{device.lower()}"

    def run_det(self, blob):
        res = self.det_req.infer({0: blob})
        return [res[o] for o in self.det.outputs]

    def run_rec(self, x):
        out, n, B = [], len(x), self.REC_BATCH
        i = 0
        while i < n:
            chunk = x[i:i + B]
            if len(chunk) == B:
                out.append(self.recN(chunk)[0])
            elif len(chunk) <= 3:
                out.extend(self.rec1(c[None])[0] for c in chunk)
            else:
                pad = np.zeros((B, *chunk.shape[1:]), np.float32)
                pad[:len(chunk)] = chunk
                out.append(self.recN(pad)[0][:len(chunk)])
            i += B
        return np.concatenate(out)


def _make_runner(det_path, rec_path):
    want = config.FACE_DEVICE
    if want in ("auto", "gpu", "openvino-cpu"):
        try:
            import openvino as ov

            devs = ov.Core().available_devices
            order = {"auto": ["GPU", "CPU"], "gpu": ["GPU"], "openvino-cpu": ["CPU"]}[want]
            for d in order:
                if d in devs:
                    try:
                        return _OvRunner(det_path, rec_path, d)
                    except Exception:
                        continue
        except ImportError:
            pass
    return _OrtRunner(det_path, rec_path)


def _nms(dets: np.ndarray, thresh: float) -> list[int]:
    x1, y1, x2, y2, s = dets.T
    areas = (x2 - x1 + 1) * (y2 - y1 + 1)
    order = s.argsort()[::-1]
    keep = []
    while order.size:
        i = order[0]
        keep.append(int(i))
        xx1 = np.maximum(x1[i], x1[order[1:]])
        yy1 = np.maximum(y1[i], y1[order[1:]])
        xx2 = np.minimum(x2[i], x2[order[1:]])
        yy2 = np.minimum(y2[i], y2[order[1:]])
        inter = np.maximum(0, xx2 - xx1 + 1) * np.maximum(0, yy2 - yy1 + 1)
        ovr = inter / (areas[i] + areas[order[1:]] - inter)
        order = order[np.where(ovr <= thresh)[0] + 1]
    return keep


class FaceModel:
    def __init__(self):
        if not config.FACE_DET_MODEL.exists() or not config.FACE_REC_MODEL.exists():
            raise FileNotFoundError(
                "Face models missing. Run once:  .venv\\Scripts\\python scripts\\download_models.py"
            )
        self.runner = _make_runner(config.FACE_DET_MODEL, config.FACE_REC_MODEL)
        self.strides = [8, 16, 32]
        self.num_anchors = 2
        self._centers: dict = {}

    # ---------- detection ----------
    def detect(self, rgb: np.ndarray, thresh: float = 0.5, size: int = config.DET_SIZE) -> list[Face]:
        h, w = rgb.shape[:2]
        det_scale = min(size / w, size / h)
        nw, nh = int(round(w * det_scale)), int(round(h * det_scale))
        canvas = np.zeros((size, size, 3), dtype=np.uint8)
        canvas[:nh, :nw] = cv2.resize(rgb, (nw, nh), interpolation=cv2.INTER_AREA if det_scale < 1 else cv2.INTER_LINEAR)
        blob = ((canvas.astype(np.float32) - 127.5) / 128.0).transpose(2, 0, 1)[None]
        outs = self.runner.run_det(np.ascontiguousarray(blob))
        fmc = len(self.strides)
        all_s, all_b, all_k = [], [], []
        for i, stride in enumerate(self.strides):
            scores = outs[i].reshape(-1)
            bbox = outs[i + fmc].reshape(-1, 4) * stride
            kps = outs[i + fmc * 2].reshape(-1, 10) * stride
            fh, fw = size // stride, size // stride
            key = (fh, fw, stride)
            if key not in self._centers:
                c = np.stack(np.mgrid[:fh, :fw][::-1], axis=-1).astype(np.float32)
                c = (c * stride).reshape(-1, 2)
                c = np.stack([c] * self.num_anchors, axis=1).reshape(-1, 2)
                self._centers[key] = c
            centers = self._centers[key]
            pos = np.where(scores >= thresh)[0]
            if not pos.size:
                continue
            c = centers[pos]
            b = bbox[pos]
            boxes = np.stack([c[:, 0] - b[:, 0], c[:, 1] - b[:, 1], c[:, 0] + b[:, 2], c[:, 1] + b[:, 3]], axis=1)
            k = kps[pos].reshape(-1, 5, 2) + c[:, None, :]
            all_s.append(scores[pos]); all_b.append(boxes); all_k.append(k)
        if not all_s:
            return []
        s = np.concatenate(all_s)
        b = np.concatenate(all_b) / det_scale
        k = np.concatenate(all_k) / det_scale
        keep = _nms(np.hstack([b, s[:, None]]).astype(np.float32), 0.4)
        return [Face(box=b[i], kps=k[i], score=float(s[i])) for i in keep]

    # ---------- alignment + fingerprint ----------
    @staticmethod
    def align(rgb: np.ndarray, kps: np.ndarray) -> np.ndarray:
        M, _ = cv2.estimateAffinePartial2D(kps.astype(np.float32), ARCFACE_DST, method=cv2.LMEDS)
        return cv2.warpAffine(rgb, M, (112, 112), borderValue=0)

    def embed(self, crops: list[np.ndarray]) -> np.ndarray:
        if not crops:
            return np.zeros((0, 512), np.float32)
        x = (np.stack(crops).astype(np.float32) - 127.5) / 127.5
        x = np.ascontiguousarray(x.transpose(0, 3, 1, 2))
        e = self.runner.run_rec(x).astype(np.float32)
        return e / np.linalg.norm(e, axis=1, keepdims=True).clip(1e-9)

    def analyze(self, rgb: np.ndarray, min_score: float = config.DET_SCORE_MIN,
                min_px: float = 0) -> list[Face]:
        """Detect, filter, align and embed all faces in an RGB image."""
        faces = [f for f in self.detect(rgb, thresh=min(0.5, min_score)) if f.score >= min_score and f.width >= min_px]
        if not faces:
            return []
        crops = [self.align(rgb, f.kps) for f in faces]
        embs = self.embed(crops)
        for f, c, e in zip(faces, crops, embs):
            f.crop, f.emb = c, e
        faces.sort(key=lambda f: f.width, reverse=True)
        return faces


_model: FaceModel | None = None


def get_model() -> FaceModel:
    global _model
    if _model is None:
        _model = FaceModel()
    return _model
