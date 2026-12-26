"""Cắt ảnh panel từ ảnh trang, hoàn toàn trong RAM (không ghi file tạm xuống đĩa)."""

import io
from dataclasses import dataclass

from PIL import Image, ImageDraw, ImageOps

from crt_shared.errors import DataInvalidError

JPEG_MAX_SIDE = 65500  # Pillow / libjpeg không ghi được cạnh dài hơn


class PageImageCorruptError(DataInvalidError):
    """File ảnh trang có trên storage nhưng không giải mã được."""

    status_code = 422


@dataclass
class PanelCrop:
    content: bytes
    mime_type: str
    ext: str
    bbox_x: int
    bbox_y: int
    bbox_width: int
    bbox_height: int
    polygon: list[list[int]] | None


def crop_panel(
    full_img: Image.Image,
    *,
    bbox_x: int,
    bbox_y: int,
    bbox_width: int,
    bbox_height: int,
    polygon: list[list[int]] | None = None,
) -> PanelCrop:
    """Đa giác (>= 3 điểm): PNG nền trong suốt ngoài đa giác, bbox lấy theo đa giác.
    Còn lại: JPEG theo bbox (kẹp trong khung ảnh); cạnh quá dài cho JPEG thì PNG."""
    img_w, img_h = full_img.size
    # Dòng cũ có thể chứa điểm thiếu toạ độ
    polygon = [p for p in polygon or [] if len(p) >= 2]
    buf = io.BytesIO()
    if len(polygon) >= 3:
        min_x = max(0, min(p[0] for p in polygon))
        min_y = max(0, min(p[1] for p in polygon))
        max_x = min(img_w, max(p[0] for p in polygon))
        max_y = min(img_h, max(p[1] for p in polygon))
        bw = max(1, max_x - min_x)
        bh = max(1, max_y - min_y)
        crop_box = full_img.crop((min_x, min_y, min_x + bw, min_y + bh)).convert("RGBA")
        mask = Image.new("L", (bw, bh), 0)
        ImageDraw.Draw(mask).polygon(
            [(int(p[0] - min_x), int(p[1] - min_y)) for p in polygon], fill=255
        )
        final = Image.new("RGBA", (bw, bh), (255, 255, 255, 0))
        final.paste(crop_box, (0, 0), mask=mask)
        final.save(buf, "PNG")
        return PanelCrop(buf.getvalue(), "image/png", ".png", min_x, min_y, bw, bh, polygon)

    x1 = max(0, min(img_w - 1, bbox_x))
    y1 = max(0, min(img_h - 1, bbox_y))
    x2 = max(x1 + 1, min(img_w, x1 + bbox_width))
    y2 = max(y1 + 1, min(img_h, y1 + bbox_height))
    crop = full_img.crop((x1, y1, x2, y2)).convert("RGB")
    if max(crop.size) > JPEG_MAX_SIDE:
        crop.save(buf, "PNG")
        mime, ext = "image/png", ".png"
    else:
        crop.save(buf, "JPEG", quality=95)
        mime, ext = "image/jpeg", ".jpg"
    return PanelCrop(buf.getvalue(), mime, ext, bbox_x, bbox_y, bbox_width, bbox_height, None)


def upright(img: Image.Image) -> Image.Image:
    """Xoay theo thẻ EXIF: trình duyệt và worker (OpenCV) đều hiểu toạ độ theo chiều đã xoay."""
    try:
        return ImageOps.exif_transpose(img)
    except Exception:  # noqa: BLE001 - thẻ EXIF hỏng: coi như không xoay
        return img


def open_image(content: bytes) -> Image.Image:
    try:
        img = Image.open(io.BytesIO(content))
        img.load()
    except Exception as exc:  # noqa: BLE001 - Pillow ném nhiều loại lỗi tuỳ kiểu hỏng
        raise PageImageCorruptError(
            "page_image_corrupt", "Ảnh trang bị hỏng, không mở được. Hãy tải lại ảnh trang này."
        ) from exc
    return upright(img)
