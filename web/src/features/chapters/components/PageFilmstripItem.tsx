import { Badge, Image, Tooltip, Typography } from "antd";
import React from "react";

import { brokenImageSvg } from "../hooks/useMediaImage";
import type { ChapterPage, LivePageStatus } from "../types";
import { UploadStatusTag, type UploadStatus } from "./UploadStatusTag";

const { Text } = Typography;

interface PageFilmstripItemProps {
  page: ChapterPage;
  isSelected: boolean;
  panelCount: number;
  onSelect: () => void;
  /** Đang cắt cả chapter: đang chờ, đang cắt, hoặc kết quả trang vừa cắt */
  liveStatus?: LivePageStatus;
}

export const PageFilmstripItem: React.FC<PageFilmstripItemProps> = ({
  page,
  isSelected,
  panelCount,
  onSelect,
  liveStatus,
}) => {
  // Không có lần cắt nào đang chạy thì hiện kết quả cắt gần nhất đã lưu; chưa cắt thì để trống
  const live = typeof liveStatus === "object" ? liveStatus : undefined;
  const result = live ? live.status : page.panel_status;
  const error = live ? live.error : page.panel_error;
  let status: UploadStatus | undefined;
  if (liveStatus === "cutting") status = "uploading";
  else if (liveStatus === "waiting") status = "waiting";
  else if (result === "error") status = "error";
  else if (result === "ok") status = "done";
  // Trang vừa cắt xong: đếm số khung mới (chưa lưu DB) thay cho số khung cũ
  const count = live?.status === "ok" ? (live.panel_count ?? 0) : panelCount;

  const style: React.CSSProperties = {
    position: "relative",
    padding: "6px 8px",
    marginBottom: 8,
    borderRadius: 6,
    cursor: "pointer",
    border: isSelected ? "2px solid #ff7a18" : "1px solid var(--crt-border-strong)",
    backgroundColor: isSelected ? "rgba(255, 122, 24, 0.12)" : "var(--crt-item)",
    display: "flex",
    alignItems: "center",
    justifyContent: "space-between",
    userSelect: "none",
  };

  // URL có chữ ký do API trả về (không gắn access token lên URL)
  const pageImgUrl = page.file_url;

  return (
    <div
      style={style}
      onClick={onSelect}
    >
      <div style={{ display: "flex", alignItems: "center", gap: 6, minWidth: 0, flex: 1 }}>
        <Image
          src={pageImgUrl}
          width={34}
          height={46}
          style={{ objectFit: "cover", borderRadius: 4 }}
          preview={false}
          fallback={brokenImageSvg("Lỗi", 46)}
        />

        <div style={{ minWidth: 0, flex: 1 }}>
          <Text strong style={{ display: "block", fontSize: 13, lineHeight: "16px" }}>
            Trang {page.page_number}
          </Text>
          <Text type="secondary" style={{ fontSize: 11 }}>
            {page.width}x{page.height}
          </Text>
          {status && (
            <Tooltip
              title={status === "error" ? `Cắt khung lỗi sau 3 lần thử: ${error || "không rõ"}` : undefined}
            >
              <span style={{ display: "block", marginTop: 2 }}>
                <UploadStatusTag status={status} activeLabel="Đang cắt" />
              </span>
            </Tooltip>
          )}
        </div>
      </div>

      <div style={{ display: "flex", alignItems: "center", gap: 6 }} onClick={(e) => e.stopPropagation()}>
        <Badge
          count={`${count} box`}
          style={{
            backgroundColor: count > 0 ? "#1890ff" : "#595959",
            fontSize: 11,
          }}
        />
      </div>
    </div>
  );
};
