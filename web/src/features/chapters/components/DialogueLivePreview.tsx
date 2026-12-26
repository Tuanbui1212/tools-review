import { LoadingOutlined } from "@ant-design/icons";
import { Alert, Empty, Tag } from "antd";
import React from "react";

import type { LivePanelResult } from "../types";

const KIND_LABEL: Record<string, string> = {
  speech: "Thoại",
  thought: "Suy nghĩ",
  narration: "Dẫn truyện",
  sfx: "SFX",
};

interface Props {
  title: string;
  /** null: khung nằm trong lần đọc nhưng chưa xong */
  live: LivePanelResult | null;
  /** Đúng khung worker đang đọc */
  reading: boolean;
}

/**
 * Cột lời thoại khi cả chapter còn đang OCR: chỉ xem (không sửa) các câu vừa đọc của khung.
 * Câu thoại CHƯA lưu DB: lưu 1 lần khi cả chapter xong (huỷ / lỗi thì giữ lời thoại cũ).
 */
export const DialogueLivePreview: React.FC<Props> = ({ title, live, reading }) => {
  const rows = live?.status === "ok" ? (live.dialogues ?? []) : [];
  return (
    <div
      style={{
        background: "var(--crt-surface)",
        borderRadius: 12,
        border: "1px solid var(--crt-border)",
        display: "flex",
        flexDirection: "column",
        overflow: "hidden",
      }}
    >
      <div
        style={{
          padding: "10px 14px",
          borderBottom: "1px solid var(--crt-border)",
          display: "flex",
          justifyContent: "space-between",
          alignItems: "center",
          fontWeight: 700,
          fontSize: 13,
        }}
      >
        <span>{title}</span>
        {live?.status === "ok" && (
          <Tag color="green">Mới: {live.dialogue_count ?? rows.length} câu</Tag>
        )}
      </div>
      <div
        style={{
          padding: 12,
          overflow: "auto",
          display: "flex",
          flexDirection: "column",
          gap: 8,
        }}
      >
        {!live && (
          <Alert
            type="info"
            showIcon
            icon={reading ? <LoadingOutlined /> : undefined}
            message={`${reading ? "Đang đọc khung này." : "Khung này đang chờ tới lượt."} Xong sẽ hiện lời thoại ngay tại đây.`}
          />
        )}
        {live?.status === "error" && (
          <Alert
            type="error"
            showIcon
            message="Khung này OCR lỗi sau 3 lần thử"
            description={live.error || "không rõ"}
          />
        )}
        {live?.status === "ok" && (
          <>
            <Alert
              type="success"
              showIcon
              message="Bản xem trước, chưa lưu"
              description="Lời thoại được lưu khi cả chapter đọc xong; lúc đó mới sửa được."
            />
            {rows.length === 0 ? (
              <Empty description="Không có câu thoại nào trong khung này" />
            ) : (
              rows.map((d) => (
                <div
                  key={d.dialogue_order}
                  style={{
                    padding: "8px 10px",
                    borderRadius: 8,
                    border: "1px solid var(--crt-border)",
                    background: "rgba(var(--crt-tint), 0.02)",
                  }}
                >
                  <div
                    style={{
                      fontSize: 11,
                      color: "var(--crt-muted)",
                      marginBottom: 4,
                    }}
                  >
                    #{d.dialogue_order} · {KIND_LABEL[d.kind] ?? d.kind}
                    {typeof d.ocr_confidence === "number" &&
                      ` · ${Math.round(d.ocr_confidence * 100)}%`}
                  </div>
                  <div style={{ whiteSpace: "pre-wrap" }}>
                    {d.clean_text || <i>(trống)</i>}
                  </div>
                </div>
              ))
            )}
          </>
        )}
      </div>
    </div>
  );
};
