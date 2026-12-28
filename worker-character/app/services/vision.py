"""Model nhìn ảnh (ONNX, CPU): tìm đầu nhân vật và lấy đặc trưng ngoại hình (D094).

- Tìm đầu: deepghs/anime_head_detection, head_detect_v2.0_s.
- Đặc trưng: hai model CCIP ghép lại (v2-caformer_s36-10 và caformer_b36-24).
"""

from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np
import onnxruntime as ort

from app.core.config import get_settings

EMBEDDING_MODEL = "ccip-v2s36+b36"
EMBEDDING_DIM = 768  # của mỗi model; lưu nối tiếp nhau
DETECT_SIZE = 640
DETECT_THRESHOLD = 0.35
NMS_IOU = 0.5
# Chia khoảng cách của từng model cho trung vị đo trên 60 khung thử, để hai thang bằng nhau
DISTANCE_SCALES = (0.1811, 0.2294)

_CROP = 384
_MEAN = np.array([0.48145466, 0.4578275, 0.40821073])
_STD = np.array([0.26862954, 0.26130258, 0.27577711])

Box = tuple[float, float, float, float]  # x1, y1, x2, y2


@lru_cache
def _session(name: str) -> ort.InferenceSession:
    settings = get_settings()
    options = ort.SessionOptions()
    options.intra_op_num_threads = settings.character_threads
    path = Path(settings.model_dir) / f"{name}.onnx"
    return ort.InferenceSession(str(path), options, providers=["CPUExecutionProvider"])


def decode_image(content: bytes) -> np.ndarray:
    image = cv2.imdecode(np.frombuffer(content, np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        raise ValueError("Không đọc được ảnh khung")
    return image


def _nms(boxes: np.ndarray, scores: np.ndarray) -> list[int]:
    order, keep = scores.argsort()[::-1], []
    area = (boxes[:, 2] - boxes[:, 0]) * (boxes[:, 3] - boxes[:, 1])
    while len(order):
        i, rest = order[0], order[1:]
        keep.append(int(i))
        w = np.minimum(boxes[i, 2], boxes[rest, 2]) - np.maximum(boxes[i, 0], boxes[rest, 0])
        h = np.minimum(boxes[i, 3], boxes[rest, 3]) - np.maximum(boxes[i, 1], boxes[rest, 1])
        inter = np.clip(w, 0, None) * np.clip(h, 0, None)
        order = rest[inter / np.maximum(area[i] + area[rest] - inter, 1e-6) < NMS_IOU]
    return keep


def detect_heads(image: np.ndarray) -> list[tuple[Box, float]]:
    """Các đầu nhân vật trong ảnh khung, kèm độ chắc chắn, từ trái sang phải."""
    h, w = image.shape[:2]
    ratio = DETECT_SIZE / max(h, w)
    size = (max(1, round(w * ratio)), max(1, round(h * ratio)))
    resized = cv2.resize(
        image, size, interpolation=cv2.INTER_AREA if ratio < 1 else cv2.INTER_CUBIC
    )
    canvas = np.full((-(-size[1] // 32) * 32, -(-size[0] // 32) * 32, 3), 114, np.uint8)
    canvas[: size[1], : size[0]] = resized
    tensor = canvas[:, :, ::-1].transpose(2, 0, 1)[None].astype(np.float32) / 255
    out = _session("head").run(None, {"images": tensor})[0][0]
    if out.shape[0] < out.shape[1]:
        out = out.T
    out = out[out[:, 4] >= DETECT_THRESHOLD]
    if not len(out):
        return []
    half = out[:, 2:4] / 2
    boxes = np.concatenate([out[:, :2] - half, out[:, :2] + half], axis=1) / ratio
    boxes = np.clip(boxes, 0, [w, h, w, h])
    heads = [
        (tuple(float(v) for v in boxes[i]), min(1.0, float(out[i, 4])))
        for i in _nms(boxes, out[:, 4])
    ]
    heads = [x for x in heads if x[0][2] - x[0][0] >= 1 and x[0][3] - x[0][1] >= 1]
    return sorted(heads, key=lambda x: x[0][0])


def embed_head(image: np.ndarray, box: Box) -> np.ndarray:
    """Đặc trưng của một đầu (hai model nối tiếp). Cắt rộng hơn vùng đầu một chút để có tóc, cổ."""
    x1, y1, x2, y2 = box
    w, h = x2 - x1, y2 - y1
    crop = image[
        max(0, int(y1 - 0.1 * h)) : int(y2 + 0.15 * h) + 1,
        max(0, int(x1 - 0.15 * w)) : int(x2 + 0.15 * w) + 1,
    ]
    if not crop.size:
        raise ValueError("Vùng nhân vật nằm ngoài ảnh khung")
    crop = cv2.resize(
        crop,
        (_CROP, _CROP),
        interpolation=cv2.INTER_CUBIC if max(crop.shape) < _CROP else cv2.INTER_AREA,
    )
    tensor = ((crop[:, :, ::-1] / 255.0 - _MEAN) / _STD).transpose(2, 0, 1)[None]
    tensor = tensor.astype(np.float32)
    return np.concatenate(
        [_session(n).run(None, {"input": tensor})[0].reshape(-1) for n in ("ccip_v2", "ccip_b36")]
    )


def distances(embeddings: np.ndarray) -> np.ndarray:
    """Khoảng cách từng cặp; càng nhỏ càng giống. Trung bình hai model trên cùng một thang."""
    n = len(embeddings)
    if n < 2:
        return np.zeros((n, n))
    parts = (embeddings[:, :EMBEDDING_DIM], embeddings[:, EMBEDDING_DIM:])
    total = np.zeros((n, n))
    for name, part, scale in zip(
        ("ccip_v2_metric", "ccip_b36_metric"), parts, DISTANCE_SCALES, strict=True
    ):
        total += _session(name).run(None, {"input": part.astype(np.float32)})[0] / scale
    return total / 2
