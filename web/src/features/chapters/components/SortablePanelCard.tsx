import { imageSkeleton } from "@crt/shared";
import {
  ArrowDownOutlined,
  ArrowUpOutlined,
  HolderOutlined,
} from "@ant-design/icons";
import { useSortable } from "@dnd-kit/sortable";
import { CSS } from "@dnd-kit/utilities";
import { Button, Card, Image } from "antd";
import React from "react";

import { brokenImageSvg } from "../hooks/useMediaImage";
import type { ChapterPanel } from "../types";
import { CardTitleRow } from "./CardTitleRow";

interface SortablePanelCardProps {
  panel: ChapterPanel;
  pageNumber?: number;
  index: number;
  total: number;
  chapterId: number;
  canEdit?: boolean;
  onMoveUp: () => void;
  onMoveDown: () => void;
}

export const SortablePanelCard: React.FC<SortablePanelCardProps> = ({
  panel,
  pageNumber,
  index,
  total,
  canEdit = true,
  onMoveUp,
  onMoveDown,
}) => {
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
    opacity: isDragging ? 0.4 : 1,
    zIndex: isDragging ? 99 : 1,
    position: "relative",
    marginBottom: 8,
    background: isDragging ? "var(--crt-item-active)" : "var(--crt-item)",
    borderColor: isDragging ? "var(--crt-blue)" : "var(--crt-border-strong)",
  };

  // URL có chữ ký do API trả về (không gắn access token lên URL)
  const panelImgUrl = panel.image_url || brokenImageSvg("Chưa có ảnh", 60);

  return (
    <div ref={setNodeRef} style={style}>
      <Card size="small" bodyStyle={{ padding: "8px 10px" }} style={{ background: "transparent" }}>
        <CardTitleRow
          title={`Khung #${panel.panel_index_in_page}`}
          sub={pageNumber ? `Trang ${pageNumber}` : undefined}
        />
        <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
          {canEdit && (
            <div
              {...attributes}
              {...listeners}
              style={{
                cursor: "grab",
                display: "flex",
                alignItems: "center",
                justifyContent: "center",
                color: "var(--crt-muted)",
                padding: "8px 2px",
                userSelect: "none",
              }}
              title="Kéo thả để đổi thứ tự"
            >
              <HolderOutlined style={{ fontSize: 16 }} />
            </div>
          )}

          <Image
            src={panelImgUrl}
            width={60}
            height={60}
            style={{ objectFit: "contain", background: "var(--crt-image-bg)", borderRadius: 4 }}
            placeholder={imageSkeleton}
            fallback={brokenImageSvg("Ảnh lỗi", 60)}
          />

          <div style={{ flex: 1, minWidth: 0 }}>
            <div style={{ fontSize: 11, color: "var(--crt-muted)" }}>
              Box: ({panel.bbox_x}, {panel.bbox_y})
            </div>
            <div style={{ fontSize: 11, color: "var(--crt-muted)" }}>
              Size: {panel.bbox_width}x{panel.bbox_height}px
            </div>
          </div>

          {canEdit && (
            <div style={{ display: "flex", flexDirection: "column", gap: 2 }}>
              <Button
                type="text"
                size="small"
                icon={<ArrowUpOutlined style={{ fontSize: 12 }} />}
                disabled={index === 0}
                onClick={onMoveUp}
                title="Đổi thứ tự lên trên"
                style={{ padding: "0 4px", height: 22 }}
              />
              <Button
                type="text"
                size="small"
                icon={<ArrowDownOutlined style={{ fontSize: 12 }} />}
                disabled={index === total - 1}
                onClick={onMoveDown}
                title="Đổi thứ tự xuống dưới"
                style={{ padding: "0 4px", height: 22 }}
              />
            </div>
          )}
        </div>
      </Card>
    </div>
  );
};

