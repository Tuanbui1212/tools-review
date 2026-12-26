"""Nhận diện lời thoại & OCR cho panel truyện tranh (Module 06).

Kiến trúc đã chốt (xem Docs/03-modules/module-06-nhan-dien-loi-thoai-va-ocr.md, Q1/Q2):
1. Phát hiện dòng chữ: RapidOCR (ONNX của PaddleOCR PP-OCRv4 det) -> polygon từng dòng chữ.
2. Gom các dòng gần nhau thành 1 bong bóng thoại.
3. Đọc chữ: VietOCR (vgg_transformer, PyTorch, chạy GPU nếu có) cho tiếng Việt/Anh.
   Tesseract là phương án dự phòng (ngôn ngữ khác, hoặc khi VietOCR không nạp được).

Model được nạp lười (lazy) 1 lần cho mỗi process worker và dùng chung giữa các task.
"""

from __future__ import annotations

import os
import re
import threading
import time
from typing import Any

import cv2
import numpy as np

from app.core.logger import log_dialogue, log_dialogue_error

# Ngôn ngữ VietOCR đọc được (bảng chữ Latin có dấu tiếng Việt)
VIETOCR_LANGS = {"vi", "vietnamese", "en", "english"}

# Ngưỡng lọc rác (đã đo trên chapter mẫu, xem Docs module 06 mục 7)
# Chapter 7 (30 panel): rác <= 0.61, chữ thật >= 0.73
LINE_MIN_PROB = float(os.getenv("OCR_LINE_MIN_PROB", "0.35"))
BUBBLE_MIN_PROB = float(os.getenv("OCR_BUBBLE_MIN_PROB", "0.65"))

# Dòng chữ nền tối (hộp dẫn truyện đen chữ trắng) -> đảo màu trước khi đọc
DARK_BG_THRESHOLD = 110

_TESS_LANG = {
    "vi": "vie",
    "vietnamese": "vie",
    "ja": "jpn",
    "japan": "jpn",
    "zh": "chi_sim",
    "chinese": "chi_sim",
    "ko": "kor",
    "korean": "kor",
}

# Nạp model lỗi (hết VRAM, file tạm khoá...): chờ chừng này giây rồi mới thử nạp lại
MODEL_RETRY_SECONDS = 60.0

_LETTER_RE = re.compile(r"[^\W\d_]", re.UNICODE)


def _count_letters(text: str) -> int:
    return len(_LETTER_RE.findall(text or ""))


class _ModelHub:
    """Giữ model dùng chung trong 1 process (thread-safe, nạp lười)."""

    _lock = threading.Lock()
    _detector: Any = None
    _detector_failed_at: float | None = None
    _vietocr: Any = None
    _vietocr_failed_at: float | None = None
    _device: str | None = None
    _tesseract: bool | None = None

    @staticmethod
    def _cooling(failed_at: float | None) -> bool:
        """Vừa nạp lỗi: chưa thử lại ngay (mỗi khung nạp lại 1 lần thì quá chậm)."""
        return failed_at is not None and time.monotonic() - failed_at < MODEL_RETRY_SECONDS

    @classmethod
    def device(cls) -> str:
        if cls._device is None:
            wanted = os.getenv("OCR_DEVICE", "auto").lower()
            device = "cpu"
            if wanted in ("auto", "cuda"):
                try:
                    import torch

                    if torch.cuda.is_available():
                        device = "cuda"
                    elif wanted == "cuda":
                        log_dialogue("[OCR] OCR_DEVICE=cuda nhưng không thấy GPU, chuyển sang CPU.")
                except Exception:
                    pass
            cls._device = device
        return cls._device

    @classmethod
    def detector(cls) -> Any | None:
        if cls._detector is not None or cls._cooling(cls._detector_failed_at):
            return cls._detector
        with cls._lock:
            if cls._detector is None and not cls._cooling(cls._detector_failed_at):
                try:
                    from rapidocr_onnxruntime import RapidOCR

                    cls._detector = RapidOCR()
                    log_dialogue("[OCR] Đã nạp bộ phát hiện chữ RapidOCR (PP-OCRv4 det).")
                except Exception as e:
                    cls._detector_failed_at = time.monotonic()
                    log_dialogue_error("[OCR] Không nạp được RapidOCR", e)
        return cls._detector

    @classmethod
    def vietocr(cls) -> Any | None:
        if cls._vietocr is not None or cls._cooling(cls._vietocr_failed_at):
            return cls._vietocr
        with cls._lock:
            if cls._vietocr is None and not cls._cooling(cls._vietocr_failed_at):
                try:
                    from vietocr.tool.config import Cfg
                    from vietocr.tool.predictor import Predictor

                    cfg = Cfg.load_config_from_name("vgg_transformer")
                    weights = os.getenv(
                        "VIETOCR_WEIGHTS", "/opt/models/vietocr/vgg_transformer.pth"
                    )
                    if os.path.exists(weights):
                        cfg["weights"] = weights
                    cfg["cnn"]["pretrained"] = False
                    cfg["device"] = cls.device()
                    cls._vietocr = Predictor(cfg)
                    log_dialogue(f"[OCR] Đã nạp VietOCR vgg_transformer (device={cfg['device']}).")
                except Exception as e:
                    cls._vietocr_failed_at = time.monotonic()
                    log_dialogue_error("[OCR] Không nạp được VietOCR", e)
        return cls._vietocr

    @classmethod
    def tesseract_available(cls) -> bool:
        if cls._tesseract is None:
            try:
                import pytesseract

                pytesseract.get_tesseract_version()
                cls._tesseract = True
            except Exception:
                cls._tesseract = False
        return cls._tesseract


def warmup() -> None:
    """Nạp sẵn model khi process worker khởi động để task đầu tiên không bị chậm."""
    _ModelHub.detector()
    _ModelHub.vietocr()


def available_engines() -> dict[str, Any]:
    return {
        "detector": _ModelHub.detector() is not None,
        "vietocr": _ModelHub.vietocr() is not None,
        "tesseract": _ModelHub.tesseract_available(),
        "device": _ModelHub.device(),
    }


def group_lines_into_bubbles(boxes: list[tuple[int, int, int, int]]) -> list[list[int]]:
    """Gom các dòng chữ nằm sát nhau theo chiều dọc thành 1 bong bóng (union-find).

    Hai dòng thuộc cùng bong bóng khi khoảng cách dọc < 0.9 chiều cao dòng
    và chúng chồng nhau theo chiều ngang hoặc gần như cùng tâm (chữ căn giữa).
    """
    n = len(boxes)
    parent = list(range(n))

    def find(a: int) -> int:
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    for i in range(n):
        x1, y1, w1, h1 = boxes[i]
        for j in range(i + 1, n):
            x2, y2, w2, h2 = boxes[j]
            line_h = max(1, min(h1, h2))
            v_gap = max(y1, y2) - min(y1 + h1, y2 + h2)
            h_overlap = min(x1 + w1, x2 + w2) - max(x1, x2)
            centered = abs((x1 + w1 / 2) - (x2 + w2 / 2)) < 0.6 * max(w1, w2)
            # Dòng xếp chồng trong cùng bong bóng
            stacked = v_gap < 0.9 * line_h and (h_overlap > 0 or centered)
            # Các đoạn của cùng 1 dòng bị bộ phát hiện tách rời theo chiều ngang.
            # Khoảng trống phải cỡ khoảng cách giữa 2 từ, nếu rộng hơn thường là 2 bong bóng sát nhau.
            same_row = (
                abs((y1 + h1 / 2) - (y2 + h2 / 2)) < 0.3 * line_h
                and abs(h1 - h2) < 0.35 * max(h1, h2)
                and -h_overlap < 0.6 * line_h
            )
            if stacked or same_row:
                parent[find(i)] = find(j)

    groups: dict[int, list[int]] = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(i)
    return [order_lines(g, boxes) for g in groups.values()]


def order_lines(indices: list[int], boxes: list[tuple[int, int, int, int]]) -> list[int]:
    """Sắp các dòng trong 1 bong bóng: theo hàng từ trên xuống, trong hàng từ trái sang phải."""
    by_center = sorted(indices, key=lambda i: boxes[i][1] + boxes[i][3] / 2)
    rows: list[list[int]] = []
    for i in by_center:
        cy = boxes[i][1] + boxes[i][3] / 2
        if rows:
            last = rows[-1][0]
            last_cy = boxes[last][1] + boxes[last][3] / 2
            if abs(cy - last_cy) < 0.5 * min(boxes[i][3], boxes[last][3]):
                rows[-1].append(i)
                continue
        rows.append([i])
    return [i for row in rows for i in sorted(row, key=lambda k: boxes[k][0])]


class OCRService:
    """API dùng trong các task Celery. Các hàm public giữ nguyên chữ ký cũ."""

    # ------------------------------------------------------------------ engine
    @staticmethod
    def resolve_engine(ocr_engine: str, source_lang: str) -> str:
        """Chọn engine đọc chữ thực tế. Giá trị cũ (paddleocr/manga-ocr/gemini) coi như auto."""
        if ocr_engine == "tesseract":
            return "tesseract"
        if source_lang in VIETOCR_LANGS and _ModelHub.vietocr() is not None:
            return "vietocr"
        return "tesseract"

    # --------------------------------------------------------------- detection
    def _detect_lines(self, img: np.ndarray) -> list[tuple[int, int, int, int]]:
        det = _ModelHub.detector()
        if det is None:
            # Không được trả rỗng: khung sẽ bị coi là "không có chữ" và lời thoại cũ bị xoá
            raise RuntimeError("Bộ phát hiện chữ (RapidOCR) chưa nạp được, xem log worker-ocr")
        result, _ = det(img, use_det=True, use_cls=False, use_rec=False)
        boxes: list[tuple[int, int, int, int]] = []
        for poly in result or []:
            x, y, w, h = cv2.boundingRect(np.array(poly, dtype=np.int32))
            if w >= 6 and h >= 6:
                boxes.append((int(x), int(y), int(w), int(h)))
        return boxes

    # ------------------------------------------------------------- recognition
    @staticmethod
    def _prepare_line_crop(img: np.ndarray, box: tuple[int, int, int, int]) -> np.ndarray:
        h, w = img.shape[:2]
        x, y, bw, bh = box
        pad = max(2, int(bh * 0.15))
        x0, y0 = max(0, x - pad), max(0, y - pad)
        x1, y1 = min(w, x + bw + pad), min(h, y + bh + pad)
        crop = img[y0:y1, x0:x1]
        gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
        if float(np.mean(gray)) < DARK_BG_THRESHOLD:
            crop = cv2.bitwise_not(crop)
        return crop

    def _read_lines_vietocr(self, crops: list[np.ndarray]) -> list[tuple[str, float]]:
        from PIL import Image

        rec = _ModelHub.vietocr()
        pil_imgs = [Image.fromarray(cv2.cvtColor(c, cv2.COLOR_BGR2RGB)) for c in crops]
        texts, probs = rec.predict_batch(pil_imgs, return_prob=True)
        return [(str(t).strip(), float(p)) for t, p in zip(texts, probs, strict=False)]

    def _read_tesseract(self, crop: np.ndarray, source_lang: str) -> tuple[str, float]:
        """Đọc 1 vùng bằng Tesseract (1 lần, PSM 6) - chỉ dùng làm dự phòng."""
        if crop is None or crop.size == 0:
            return "", 0.0
        if not _ModelHub.tesseract_available():
            raise RuntimeError("Không có engine đọc chữ (VietOCR / Tesseract) trên worker này")
        import pytesseract
        from pytesseract import Output

        gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY) if crop.ndim == 3 else crop
        if float(np.mean(gray)) < DARK_BG_THRESHOLD:
            gray = cv2.bitwise_not(gray)
        h, w = gray.shape[:2]
        scale = 3 if min(h, w) < 80 else (2 if min(h, w) < 250 else 1)
        if scale > 1:
            gray = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
        _, binary = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
        binary = cv2.copyMakeBorder(binary, 20, 20, 20, 20, cv2.BORDER_CONSTANT, value=255)

        data = pytesseract.image_to_data(
            binary,
            lang=_TESS_LANG.get(source_lang, "eng"),
            config="--psm 6",
            output_type=Output.DICT,
        )
        words, confs = [], []
        for text, conf in zip(data["text"], data["conf"], strict=False):
            text = text.strip()
            conf = float(conf)
            if text and conf >= 0:
                words.append(text)
                confs.append(conf)
        if not words:
            return "", 0.0
        return " ".join(words), round(float(np.mean(confs)) / 100.0, 2)

    def _read_boxes(
        self, img: np.ndarray, boxes: list[tuple[int, int, int, int]], engine: str, source_lang: str
    ) -> list[tuple[str, float]]:
        crops = [self._prepare_line_crop(img, b) for b in boxes]
        if not crops:
            return []
        if engine == "vietocr":
            return self._read_lines_vietocr(crops)
        return [self._read_tesseract(c, source_lang) for c in crops]

    # ------------------------------------------------------------------ public
    def recognize_crop_text(
        self,
        crop_img: np.ndarray,
        *,
        source_lang: str = "vi",
        ocr_engine: str = "auto",
        bx: int = 0,
        by: int = 0,
    ) -> tuple[str, float, str]:
        """Đọc chữ trong 1 vùng do người dùng khoanh. Trả về (text, confidence, engine)."""
        if crop_img is None or crop_img.size == 0:
            return "", 0.0, "none"
        engine = self.resolve_engine(ocr_engine, source_lang)

        # Thêm viền trắng để bộ phát hiện không mất chữ sát mép vùng khoanh
        padded = cv2.copyMakeBorder(crop_img, 12, 12, 12, 12, cv2.BORDER_REPLICATE)
        boxes = self._detect_lines(padded)

        if boxes:
            boxes = [boxes[i] for i in order_lines(list(range(len(boxes))), boxes)]
            reads = self._read_boxes(padded, boxes, engine, source_lang)
            # Vùng do người dùng chọn: chỉ bỏ dòng không có chữ cái hoặc gần như chắc chắn là rác
            reads = [(t, p) for t, p in reads if _count_letters(t) >= 1 and p >= LINE_MIN_PROB]
        elif engine == "vietocr":
            # Không phát hiện được dòng nào: thử đọc nguyên vùng như 1 dòng
            reads = self._read_lines_vietocr(
                [self._prepare_line_crop(crop_img, (0, 0, *crop_img.shape[1::-1]))]
            )
        else:
            reads = [self._read_tesseract(crop_img, source_lang)]

        reads = [(t, p) for t, p in reads if t]
        if not reads:
            log_dialogue(f"    -> [OCR vùng {bx},{by}] không thấy chữ ({engine})")
            return "", 0.0, engine

        text = normalize_text(" ".join(t for t, _ in reads))
        conf = round(float(np.mean([p for _, p in reads])), 2)
        log_dialogue(f"    -> [OCR vùng {bx},{by}] [{engine}] '{text}' (conf={conf:.2f})")
        return text, conf, engine

    def detect_bubbles_and_ocr(
        self,
        image_bytes: bytes,
        *,
        source_lang: str = "vi",
        reading_direction: str = "rtl",
        ocr_engine: str = "auto",
        detect_sfx: bool = False,
        glossary: list[dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        """Phát hiện bong bóng thoại trên 1 panel và đọc chữ."""
        glossary = glossary or []
        img = cv2.imdecode(np.frombuffer(image_bytes, np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            raise ValueError("Không giải mã được ảnh panel (file hỏng hoặc sai định dạng)")
        h, w = img.shape[:2]
        if w < 20 or h < 20:
            log_dialogue(f"  [Bỏ qua] Panel quá nhỏ ({w}x{h} px).")
            return []

        engine = self.resolve_engine(ocr_engine, source_lang)
        bubbles: list[dict[str, Any]] = []
        try:
            boxes = self._detect_lines(img)
            if not boxes:
                return []
            reads = self._read_boxes(img, boxes, engine, source_lang)

            # 1. Lọc dòng rác (nét vẽ bị nhận nhầm là chữ)
            def _line_ok(text: str, prob: float) -> bool:
                letters = _count_letters(text)
                if letters == 0:
                    return False
                if detect_sfx:
                    return True
                # Mẩu ngắn (1-2 chữ cái) dễ là nét vẽ -> đòi hỏi độ tin cậy cao hơn
                return prob >= (BUBBLE_MIN_PROB if letters <= 2 else LINE_MIN_PROB)

            keep = [i for i, (text, prob) in enumerate(reads) if _line_ok(text, prob)]
            kept_boxes = [boxes[i] for i in keep]
            kept_reads = [reads[i] for i in keep]

            # 2. Gom dòng thành bong bóng
            for grp in group_lines_into_bubbles(kept_boxes):
                xs = [kept_boxes[i][0] for i in grp]
                ys = [kept_boxes[i][1] for i in grp]
                xe = [kept_boxes[i][0] + kept_boxes[i][2] for i in grp]
                ye = [kept_boxes[i][1] + kept_boxes[i][3] for i in grp]
                text = normalize_text(" ".join(kept_reads[i][0] for i in grp))
                prob = round(float(np.mean([kept_reads[i][1] for i in grp])), 2)

                kind = self._classify(img, (min(xs), min(ys), max(xe) - min(xs), max(ye) - min(ys)))
                is_noise = _count_letters(text) < 2 or prob < BUBBLE_MIN_PROB
                if is_noise:
                    if not detect_sfx:
                        continue
                    kind = "sfx"

                pad = 6
                bx0, by0 = max(0, min(xs) - pad), max(0, min(ys) - pad)
                bx1, by1 = min(w, max(xe) + pad), min(h, max(ye) + pad)
                bubbles.append(
                    {
                        "bbox_x": int(bx0),
                        "bbox_y": int(by0),
                        "bbox_width": int(bx1 - bx0),
                        "bbox_height": int(by1 - by0),
                        "polygon_points": None,
                        "kind": kind,
                        "source_text": text,
                        "clean_text": self.apply_glossary(text, glossary),
                        "ocr_confidence": prob,
                        "ocr_engine": engine,
                    }
                )
                log_dialogue(f"    -> [{engine}] ({kind}, conf={prob:.2f}) '{text}'")
        except Exception as e:
            # Báo lên cho task tự thử lại / đánh dấu khung lỗi (không trả kết quả rỗng giả)
            log_dialogue_error(f"Lỗi OCR panel ({w}x{h})", e)
            raise

        return self.sort_reading_order(bubbles, reading_direction=reading_direction)

    @staticmethod
    def _classify(img: np.ndarray, box: tuple[int, int, int, int]) -> str:
        """Phân loại theo hình thái: chữ trên nền tối = hộp dẫn truyện, còn lại = lời thoại."""
        x, y, bw, bh = box
        region = img[y : y + bh, x : x + bw]
        if region.size == 0:
            return "speech"
        gray = cv2.cvtColor(region, cv2.COLOR_BGR2GRAY)
        return "narration" if float(np.mean(gray)) < DARK_BG_THRESHOLD else "speech"

    def apply_glossary(self, text: str, glossary: list[dict[str, Any]]) -> str:
        """Thay từ OCR sai bằng từ chuẩn trong Glossary (chỉ thay nguyên từ, không thay giữa từ)."""
        if not text or not glossary:
            return text
        result = text
        for item in glossary:
            src = (item.get("term_source") or "").strip()
            target = item.get("term_target")
            if not src or target is None:
                continue
            pattern = re.compile(rf"(?<!\w){re.escape(src)}(?!\w)", re.IGNORECASE | re.UNICODE)
            new_result = pattern.sub(lambda _m, t=target: t, result)
            if new_result != result:
                log_dialogue(f"    -> [Glossary] '{src}' -> '{target}'")
                result = new_result
        return result

    def sort_reading_order(
        self, bubbles: list[dict[str, Any]], reading_direction: str = "rtl"
    ) -> list[dict[str, Any]]:
        """Sắp xếp thứ tự đọc (dialogue_order = 1, 2, 3...) theo hướng đọc của dự án.

        Gom bong bóng thành hàng theo độ chồng lấn dọc, tương đối theo chiều cao bong bóng
        (không dùng khoảng pixel cố định — trước đây 2 bong bóng ở y=79 và y=81 bị tách
        thành 2 hàng). Bong bóng vào 1 hàng khi tâm dọc của nó nằm trong khoảng cao của hàng,
        hoặc tâm hàng nằm trong khoảng cao của nó. Hàng đọc từ trên xuống; trong hàng:
        rtl phải -> trái, ltr / ttb (webtoon) trái -> phải.
        """
        if not bubbles:
            return []

        def center_y(b: dict[str, Any]) -> float:
            return b["bbox_y"] + b["bbox_height"] / 2

        rows: list[list[dict[str, Any]]] = []
        for b in sorted(bubbles, key=lambda item: (item["bbox_y"], item["bbox_x"])):
            cy = center_y(b)
            for row in rows:
                top = min(r["bbox_y"] for r in row)
                bottom = max(r["bbox_y"] + r["bbox_height"] for r in row)
                row_cy = sum(center_y(r) for r in row) / len(row)
                if top <= cy <= bottom or b["bbox_y"] <= row_cy <= b["bbox_y"] + b["bbox_height"]:
                    row.append(b)
                    break
            else:
                rows.append([b])

        rows.sort(key=lambda row: min(r["bbox_y"] for r in row))
        right_to_left = reading_direction == "rtl"
        sorted_bubbles: list[dict[str, Any]] = []
        for row in rows:
            row.sort(key=lambda r: r["bbox_x"], reverse=right_to_left)
            sorted_bubbles.extend(row)

        for idx, b in enumerate(sorted_bubbles, start=1):
            b["dialogue_order"] = idx
        return sorted_bubbles


def normalize_text(text: str) -> str:
    """Chuẩn hoá khoảng trắng và dấu câu hay bị đọc lệch."""
    text = re.sub(r"\s+", " ", text or "").strip()
    text = re.sub(r"\s+([,.!?:;…])", r"\1", text)
    text = re.sub(r"\.{4,}", "...", text)
    return text
