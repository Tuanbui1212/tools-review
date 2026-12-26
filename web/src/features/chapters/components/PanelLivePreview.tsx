import { LoadingOutlined } from "@ant-design/icons";
import { Alert, Card, Typography } from "antd";
import React from "react";

import { useMediaImage } from "../hooks/useMediaImage";
import type { ChapterPage, LivePageResult } from "../types";

const { Text } = Typography;

interface Props {
  page: ChapterPage;
  /** null: trang nằm trong lần cắt nhưng chưa xong */
  live: LivePageResult | null;
  /** Trang đang được worker cắt */
  cutting: boolean;
}

/**
 * Bản xem trước khung vừa cắt của 1 trang khi cả chapter còn đang cắt.
 * Chỉ vẽ toạ độ lên ảnh trang; khung CHƯA lưu DB (lưu 1 lần khi cả chapter xong).
 */
export const PanelLivePreview: React.FC<Props> = ({ page, live, cutting }) => {
  const image = useMediaImage(page.file_url);
  const boxes = live?.status === "ok" ? (live.boxes ?? []) : [];

  return (
    <Card size="small" title={`Trang ${page.page_number} — đang cắt khung`}>
      {!live && (
        <Alert
          type="info"
          showIcon
          icon={cutting ? <LoadingOutlined /> : undefined}
          message={`${cutting ? "Đang cắt trang này." : "Trang này đang chờ tới lượt."} Xong sẽ hiện khung mới ngay tại đây.`}
        />
      )}
      {live?.status === "ok" && (
        <Alert
          type="success"
          showIcon
          message={`Bản xem trước: cắt được ${live.panel_count ?? boxes.length} khung.`}
          description="Chưa lưu: khung mới được lưu khi cả chapter cắt xong (huỷ / lỗi thì giữ khung cũ)."
        />
      )}
      {live?.status === "error" && (
        <Alert
          type="error"
          showIcon
          message="Trang này cắt khung lỗi sau 3 lần thử"
          description={live.error || "không rõ"}
        />
      )}

      <div
        style={{
          marginTop: 12,
          maxHeight: "70vh",
          overflow: "auto",
          textAlign: "center",
        }}
      >
        <div
          style={{
            position: "relative",
            display: "inline-block",
            maxWidth: "100%",
          }}
        >
          {image.loading && (
            <div
              className="crt-img-loading"
              style={{
                width: page.width,
                maxWidth: "100%",
                aspectRatio: `${page.width} / ${page.height}`,
              }}
            />
          )}
          {image.failed ? (
            <Text type="secondary">
              Không tải được ảnh trang {page.page_number}.
            </Text>
          ) : (
            <img
              src={image.src}
              onLoad={image.onLoad}
              onError={image.onError}
              alt={`Trang ${page.page_number}`}
              style={{ display: image.loading ? "none" : "block", maxWidth: "100%", height: "auto" }}
            />
          )}
          {!image.failed && !image.loading && boxes.length > 0 && (
            <svg
              viewBox={`0 0 ${page.width} ${page.height}`}
              preserveAspectRatio="none"
              style={{
                position: "absolute",
                inset: 0,
                width: "100%",
                height: "100%",
                pointerEvents: "none",
              }}
            >
              {boxes.map(([x, y, w, h], i) => (
                <g key={i}>
                  <rect
                    x={x}
                    y={y}
                    width={w}
                    height={h}
                    fill="rgba(82, 196, 26, 0.18)"
                    stroke="#52c41a"
                    strokeWidth={Math.max(2, page.width / 300)}
                  />
                  <text
                    x={x + 8}
                    y={y + Math.max(28, page.width / 25)}
                    fontSize={Math.max(24, page.width / 25)}
                    fontWeight={700}
                    fill="#52c41a"
                    stroke="#000"
                    strokeWidth={1}
                  >
                    {i + 1}
                  </text>
                </g>
              ))}
            </svg>
          )}
        </div>
      </div>
    </Card>
  );
};
