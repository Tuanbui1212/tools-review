import {
  ArrowDownOutlined,
  ArrowUpOutlined,
  DeleteOutlined,
  HolderOutlined,
  ReloadOutlined,
} from "@ant-design/icons";
import { useSortable } from "@dnd-kit/sortable";
import { CSS } from "@dnd-kit/utilities";
import { Badge, Button, Popconfirm, Tooltip } from "antd";
import React from "react";

import { brokenImageSvg, useMediaImage } from "../hooks/useMediaImage";
import type { ChapterPanel, LivePanelStatus } from "../types";
import { UploadStatusTag, type UploadStatus } from "./UploadStatusTag";

interface Props {
  panel: ChapterPanel;
  pageNumber: number;
  isSelected: boolean;
  dialogueCount: number;
  chapterId: number;
  canEdit: boolean;
  index: number;
  totalInPage: number;
  onSelect: () => void;
  onMoveUp: () => void;
  onMoveDown: () => void;
  onRescanPanel?: () => void;
  isRescanning?: boolean;
  onDeletePanel?: () => void;
  /** Đang OCR cả chapter: đang chờ, đang đọc, hoặc kết quả khung vừa đọc */
  liveStatus?: LivePanelStatus;
}

export const SortableDialoguePanelItem: React.FC<Props> = ({
  panel,
  pageNumber,
  isSelected,
  dialogueCount,
  canEdit,
  index,
  totalInPage,
  onSelect,
  onMoveUp,
  onMoveDown,
  onRescanPanel,
  isRescanning = false,
  onDeletePanel,
  liveStatus,
}) => {
  // Không có lần đọc nào đang chạy thì hiện kết quả đọc gần nhất đã lưu; chưa đọc thì để trống
  const live = typeof liveStatus === "object" ? liveStatus : undefined;
  const result = live ? live.status : panel.ocr_status;
  const ocrError = live ? live.error : panel.ocr_error;
  let status: UploadStatus | undefined;
  if (isRescanning || liveStatus === "reading") status = "uploading";
  else if (liveStatus === "waiting") status = "waiting";
  else if (result === "error") status = "error";
  else if (result === "ok") status = "done";

  const {
    attributes,
    listeners,
    setNodeRef,
    transform,
    transition,
    isDragging,
  } = useSortable({
    id: panel.id,
    disabled: !canEdit,
  });

  const style: React.CSSProperties = {
    transform: CSS.Transform.toString(transform),
    transition,
    opacity: isDragging ? 0.35 : 1,
    zIndex: isDragging ? 99 : 1,
    display: "flex",
    alignItems: "center",
    gap: 8,
    padding: "6px 8px",
    borderRadius: 8,
    cursor: "pointer",
    background: isSelected ? "rgba(24, 144, 255, 0.18)" : "rgba(var(--crt-tint), 0.02)",
    border: `1px solid ${isSelected ? "var(--crt-blue)" : "var(--crt-border)"}`,
    marginBottom: 6,
    boxShadow: isSelected ? "0 0 0 1px var(--crt-blue)" : "none",
    boxSizing: "border-box",
  };

  // URL có chữ ký do API trả về (không gắn access token lên URL)
  const thumb = useMediaImage(panel.image_url);

  return (
    <div ref={setNodeRef} style={style} onClick={onSelect}>
      {/* Icon kéo thả */}
      {canEdit && (
        <div
          {...attributes}
          {...listeners}
          onClick={(e) => e.stopPropagation()}
          style={{
            cursor: "grab",
            display: "flex",
            alignItems: "center",
            justifyContent: "center",
            color: "var(--crt-muted)",
            padding: "4px 2px",
            userSelect: "none",
          }}
          title="Kéo thả đổi thứ tự khung"
        >
          <HolderOutlined style={{ fontSize: 14 }} />
        </div>
      )}

      {/* Thumbnail khung ảnh */}
      <img
        src={thumb.failed ? brokenImageSvg("Lỗi", 44) : thumb.src}
        onLoad={thumb.onLoad}
        onError={thumb.onError}
        title={thumb.failed ? "Không tải được ảnh khung" : undefined}
        alt={`Khung ${panel.panel_index_in_page}`}
        loading="lazy"
        decoding="async"
        style={{
          width: 44,
          height: 44,
          objectFit: "cover",
          borderRadius: 4,
          background: "var(--crt-image-bg)",
          flexShrink: 0,
        }}
      />

      {/* Thông tin Khung & Trang */}
      <div style={{ flex: 1, minWidth: 0 }}>
        <div
          style={{
            fontWeight: 700,
            fontSize: 12,
            color: isSelected ? "var(--crt-blue)" : "var(--crt-text)",
            whiteSpace: "nowrap",
          }}
        >
          Khung #{panel.panel_index_in_page}
        </div>
        <div style={{ fontSize: 11, color: "var(--crt-muted)" }}>
          Trang {pageNumber}
          {status && (
            <Tooltip title={status === "error" ? `OCR lỗi sau 3 lần thử: ${ocrError || "không rõ"}` : undefined}>
              <span style={{ display: "block", marginTop: 2 }}>
                <UploadStatusTag status={status} activeLabel="Đang đọc" />
              </span>
            </Tooltip>
          )}
        </div>
      </div>

      {/* Badge số câu thoại */}
      <Badge
        count={dialogueCount}
        overflowCount={99}
        style={{
          backgroundColor: dialogueCount > 0 ? "var(--crt-green)" : "#434343",
          boxShadow: "none",
          fontSize: 10,
        }}
        title={`${dialogueCount} câu thoại`}
      />

      {/* Nút quét lại chữ riêng khung này */}
      {canEdit && onRescanPanel && (
        <Tooltip title={`Quét lại chữ trong Khung #${panel.panel_index_in_page}`}>
          <Button
            type="text"
            size="small"
            icon={
              <ReloadOutlined
                spin={isRescanning}
                style={{
                  fontSize: 11,
                  color: isRescanning ? "var(--crt-blue)" : "var(--crt-muted)",
                }}
              />
            }
            loading={isRescanning}
            onClick={(e) => {
              e.stopPropagation();
              onRescanPanel();
            }}
            style={{ width: 22, height: 22, padding: 0 }}
          />
        </Tooltip>
      )}

      {/* Nút bấm Đổi thứ tự nhanh Lên / Xuống */}
      {canEdit && (
        <div
          style={{ display: "flex", flexDirection: "column", gap: 1 }}
          onClick={(e) => e.stopPropagation()}
        >
          <Button
            type="text"
            size="small"
            icon={<ArrowUpOutlined style={{ fontSize: 10 }} />}
            disabled={index === 0}
            onClick={onMoveUp}
            title="Đổi thứ tự lên trên"
            style={{ width: 20, height: 18, padding: 0 }}
          />
          <Button
            type="text"
            size="small"
            icon={<ArrowDownOutlined style={{ fontSize: 10 }} />}
            disabled={index === totalInPage - 1}
            onClick={onMoveDown}
            title="Đổi thứ tự xuống dưới"
            style={{ width: 20, height: 18, padding: 0 }}
          />
        </div>
      )}

      {/* Nút xóa khung nếu là khung thừa */}
      {canEdit && onDeletePanel && (
        <Popconfirm
          title="Xóa khung tranh thừa này?"
          description="Các câu thoại trong khung cũng sẽ bị xóa."
          onConfirm={(e) => {
            e?.stopPropagation();
            onDeletePanel();
          }}
          onCancel={(e) => e?.stopPropagation()}
          okText="Xóa"
          cancelText="Hủy"
        >
          <Button
            type="text"
            size="small"
            danger
            icon={<DeleteOutlined style={{ fontSize: 11 }} />}
            onClick={(e) => e.stopPropagation()}
            title="Xóa khung tranh thừa"
            style={{ width: 22, height: 22, padding: 0 }}
          />
        </Popconfirm>
      )}
    </div>
  );
};

