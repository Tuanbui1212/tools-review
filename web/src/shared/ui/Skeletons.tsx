import type { CSSProperties } from "react";

/** Khung chờ phủ kín chỗ của một ảnh đang tải. Dùng cho `placeholder` của antd <Image>. */
export const imageSkeleton = (
  <div className="crt-img-loading" style={{ width: "100%", height: "100%" }} />
);

/** Các hàng khung chờ cho danh sách đang tải. */
export function ListSkeleton({
  rows = 5,
  height = 58,
  style,
}: {
  rows?: number;
  height?: number;
  style?: CSSProperties;
}) {
  return (
    <div role="status" aria-label="Đang tải" style={style}>
      {Array.from({ length: rows }, (_, i) => (
        <div key={i} className="crt-img-loading" style={{ height, borderRadius: 8, marginBottom: 8 }} />
      ))}
    </div>
  );
}
