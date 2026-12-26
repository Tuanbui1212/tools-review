import { imageSkeleton } from "@crt/shared";
import { Badge, Image, Tooltip, Typography } from "antd";
import React from "react";

import { brokenImageSvg } from "../hooks/useMediaImage";
import type { ChapterPage, LivePageStatus } from "../types";
import { CardTitleRow } from "./CardTitleRow";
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
    padding: "8px 10px",
    marginBottom: 8,
    borderRadius: 6,
    cursor: "pointer",
    border: isSelected ? "2px solid #ff7a18" : "1px solid var(--crt-border-strong)",
    backgroundColor: isSelected ? "rgba(255, 122, 24, 0.12)" : "var(--crt-item)",
    userSelect: "none",
  };

  // URL có chữ ký do API trả về (không gắn access token lên URL)
  const pageImgUrl = page.file_url;

  return (
    <div
      style={style}
      onClick={onSelect}
    >
      <CardTitleRow
        title={`Trang ${page.page_number}`}
        active={isSelected}
        status={
          status && (
            <Tooltip
              title={status === "error" ? `Cắt khung lỗi sau 3 lần thử: ${error || "không rõ"}` : undefined}
            >
              <span>
                <UploadStatusTag status={status} activeLabel="Đang cắt" />
              </span>
            </Tooltip>
          )
        }
      />
      <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
        <Image
          src={pageImgUrl}
          width={34}
          height={46}
          style={{ objectFit: "cover", borderRadius: 4 }}
          preview={false}
          placeholder={imageSkeleton}
          fallback={brokenImageSvg("Lỗi", 46)}
        />

        <Text type="secondary" style={{ fontSize: 11, flex: 1, minWidth: 0 }}>
          {page.width}x{page.height}
        </Text>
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
