import type { ReactNode } from "react";

/**
 * Dòng đầu của thẻ khung / trang: tên sát trái, thông tin phụ cùng dòng, trạng thái ở góc phải trên.
 * Dùng chung cho danh sách ở màn cắt khung và màn lời thoại.
 */
export function CardTitleRow({
  title,
  sub,
  status,
  active = false,
}: {
  title: ReactNode;
  sub?: ReactNode;
  status?: ReactNode;
  active?: boolean;
}) {
  return (
    <div style={{ display: "flex", alignItems: "center", gap: 8, minHeight: 22, marginBottom: 6 }}>
      <div
        style={{
          flex: 1,
          minWidth: 0,
          overflow: "hidden",
          textOverflow: "ellipsis",
          whiteSpace: "nowrap",
          fontSize: 12,
          color: "var(--crt-muted)",
        }}
      >
        <b style={{ fontSize: 13, color: active ? "var(--crt-blue)" : "var(--crt-text)" }}>{title}</b>
        {sub && <> · {sub}</>}
      </div>
      {status && <div style={{ flexShrink: 0 }}>{status}</div>}
    </div>
  );
}
