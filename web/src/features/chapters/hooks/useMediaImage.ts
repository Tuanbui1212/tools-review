import { useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useState } from "react";

/** Ảnh thay thế khi ảnh lỗi / không có link (dùng cho antd <Image fallback> và <img>). */
export function brokenImageSvg(text = "Ảnh lỗi", size = 100): string {
  return (
    "data:image/svg+xml;utf8," +
    encodeURIComponent(
      `<svg xmlns='http://www.w3.org/2000/svg' width='${size}' height='${size}'>` +
        `<rect width='100%' height='100%' fill='#808080' fill-opacity='0.2'/>` +
        `<text x='50%' y='50%' fill='#888' font-size='${Math.max(9, Math.round(size / 7))}' ` +
        `dominant-baseline='middle' text-anchor='middle'>${text}</text></svg>`,
    )
  );
}

export const BROKEN_IMAGE = brokenImageSvg();

/**
 * Trạng thái 1 ảnh lấy từ Main (link có chữ ký):
 * - link rỗng / null -> lỗi ngay (không quay "đang tải" mãi);
 * - ảnh không tải được (hết hạn link, mất quyền, ảnh đã mất trên Drive, mất mạng) -> lỗi;
 * - `retry()`: xin lại link mới từ API (link cũ có thể đã hết hạn) rồi tải lại ảnh.
 */
export function useMediaImage(url: string | null | undefined) {
  const queryClient = useQueryClient();
  const [failed, setFailed] = useState(!url);
  const [loading, setLoading] = useState(Boolean(url));
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    setFailed(!url);
    setLoading(Boolean(url));
  }, [url]);

  const retry = useCallback(() => {
    // Link mới cho trang / khung / lời thoại đang mở (link cũ có thể đã hết hạn hoặc mất quyền)
    void queryClient.invalidateQueries({ queryKey: ["chapters"] });
    void queryClient.invalidateQueries({ queryKey: ["chapter-pages"] });
    setFailed(!url);
    setLoading(Boolean(url));
    setAttempt((n) => n + 1);
  }, [queryClient, url]);

  // Thêm tham số r khi thử lại để trình duyệt không dùng lại kết quả lỗi đã cache
  // (Main chỉ kiểm tra v / exp / u / sig, bỏ qua tham số khác).
  const src = url ? (attempt ? `${url}${url.includes("?") ? "&" : "?"}r=${attempt}` : url) : undefined;

  return {
    src,
    failed,
    loading: loading && !failed,
    retry,
    onLoad: () => {
      setLoading(false);
      setFailed(false);
    },
    onError: () => {
      setLoading(false);
      setFailed(true);
    },
  };
}
