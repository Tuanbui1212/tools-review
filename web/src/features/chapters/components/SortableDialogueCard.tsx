import {
  ArrowDownOutlined,
  ArrowUpOutlined,
  DeleteOutlined,
  HolderOutlined,
  ScanOutlined,
} from "@ant-design/icons";
import { useSortable } from "@dnd-kit/sortable";
import { CSS } from "@dnd-kit/utilities";
import { Button, Card, Input, Popconfirm, Select, Space, Tag, Tooltip } from "antd";
import React from "react";

import type { DialogueKind, PanelDialogueItem } from "../types";

// Dưới ngưỡng này nên kiểm tra lại chữ OCR (chữ đúng trên chapter mẫu thường >= 0.85)
const LOW_CONFIDENCE = 0.8;

interface Props {
  dialogue: PanelDialogueItem;
  index: number;
  total: number;
  isSelected: boolean;
  canEdit: boolean;
  canDelete?: boolean;
  kindOptions: Array<{ value: string; label: string }>;
  onSelect: () => void;
  onHover?: (hovering: boolean) => void;
  /** Chuyển con trỏ sang câu trước (-1) / sau (1). Trả về false nếu không còn câu nào. */
  onTab?: (step: 1 | -1) => boolean;
  onUpdate: (patch: Partial<PanelDialogueItem>) => void;
  onDelete: () => void;
  onMoveUp: () => void;
  onMoveDown: () => void;
  onRunOcr?: () => void;
  isOcrRunning?: boolean;
}

export const SortableDialogueCard: React.FC<Props> = ({
  dialogue,
  index,
  total,
  isSelected,
  canEdit,
  canDelete = canEdit,
  kindOptions,
  onSelect,
  onHover,
  onTab,
  onUpdate,
  onDelete,
  onMoveUp,
  onMoveDown,
  onRunOcr,
  isOcrRunning = false,
}) => {
  const sortableId = dialogue.id ? `dlg-${dialogue.id}` : `local-${index}`;

  const {
    attributes,
    listeners,
    setNodeRef,
    transform,
    transition,
    isDragging,
  } = useSortable({
    id: sortableId,
    disabled: !canEdit,
  });

  const cardStyle: React.CSSProperties = {
    transform: CSS.Transform.toString(transform),
    transition,
    opacity: isDragging ? 0.35 : 1,
    zIndex: isDragging ? 99 : 1,
    borderRadius: 8,
    borderColor: isSelected ? "var(--crt-blue)" : "var(--crt-border)",
    background: isSelected ? "rgba(24, 144, 255, 0.08)" : "var(--crt-bg)",
    boxShadow: isSelected ? "0 0 0 1px var(--crt-blue)" : "none",
    marginBottom: 8,
    boxSizing: "border-box",
  };

  return (
    <div
      ref={setNodeRef}
      style={cardStyle}
      data-dialogue-index={index}
      onClick={onSelect}
      onMouseEnter={() => onHover?.(true)}
      onMouseLeave={() => onHover?.(false)}
    >
      <Card
        size="small"
        bordered={false}
        style={{ background: "transparent" }}
        bodyStyle={{ padding: 12 }}
      >
        {/* Header câu thoại: Handle kéo thả + Order + Kind + Arrow Reorder + Xóa */}
        <div
          style={{
            display: "flex",
            justifyContent: "space-between",
            alignItems: "center",
            flexWrap: "wrap",
            gap: 6,
            marginBottom: 8,
          }}
        >
          {/* Dòng 1: ô chọn loại thoại chiếm hết phần còn lại */}
          <div style={{ display: "flex", alignItems: "center", gap: 8, width: "100%" }}>
            {/* Handle kéo thả */}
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
                  padding: "2px 4px",
                  userSelect: "none",
                }}
                title="Kéo thả để sắp xếp thứ tự câu thoại"
              >
                <HolderOutlined style={{ fontSize: 14 }} />
              </div>
            )}

            <Tag color="#1890ff" style={{ fontWeight: 700, margin: 0 }}>
              #{dialogue.dialogue_order}
            </Tag>

            <Select
              size="small"
              value={dialogue.kind}
              onChange={(val) => onUpdate({ kind: val as DialogueKind })}
              options={kindOptions}
              disabled={!canEdit}
              style={{ flex: 1, minWidth: 0 }}
              onClick={(e) => e.stopPropagation()}
            />
          </div>

          <Space size={4} onClick={(e) => e.stopPropagation()}>
            {/* Nút quét chữ OCR theo bong bóng */}
            {canEdit && onRunOcr && (
              <Tooltip title="Chạy OCR quét chữ trong vùng bong bóng này">
                <Button
                  size="small"
                  type={dialogue.clean_text ? "default" : "primary"}
                  icon={<ScanOutlined spin={isOcrRunning} />}
                  loading={isOcrRunning}
                  onClick={onRunOcr}
                  style={
                    dialogue.clean_text
                      ? { color: "var(--crt-blue)", fontSize: 11, padding: "0 6px", height: 22 }
                      : { fontSize: 11, padding: "0 6px", height: 22, background: "var(--crt-blue)", borderColor: "var(--crt-blue)" }
                  }
                >
                  Quét chữ
                </Button>
              </Tooltip>
            )}

            {/* Phím di chuyển Lên / Xuống */}
            {canEdit && (
              <div style={{ display: "flex", gap: 2 }}>
                <Button
                  type="text"
                  size="small"
                  icon={<ArrowUpOutlined style={{ fontSize: 10 }} />}
                  disabled={index === 0}
                  onClick={onMoveUp}
                  title="Di chuyển lên trước"
                  style={{ width: 22, height: 22, padding: 0 }}
                />
                <Button
                  type="text"
                  size="small"
                  icon={<ArrowDownOutlined style={{ fontSize: 10 }} />}
                  disabled={index === total - 1}
                  onClick={onMoveDown}
                  title="Di chuyển xuống sau"
                  style={{ width: 22, height: 22, padding: 0 }}
                />
              </div>
            )}

            {/* Xóa thoại */}
            {canDelete && (
              <Popconfirm
                title="Xóa câu thoại này?"
                onConfirm={onDelete}
                okText="Xóa"
                cancelText="Hủy"
              >
                <Button
                  type="text"
                  danger
                  size="small"
                  icon={<DeleteOutlined />}
                  style={{ width: 22, height: 22, padding: 0 }}
                />
              </Popconfirm>
            )}
          </Space>
        </div>

        {/* Ô nhập nội dung văn bản */}
        <Input.TextArea
          value={dialogue.clean_text}
          onChange={(e) => onUpdate({ clean_text: e.target.value })}
          placeholder="Nhập nội dung thoại..."
          autoSize={{ minRows: 2, maxRows: 5 }}
          disabled={!canEdit}
          onClick={(e) => e.stopPropagation()}
          onFocus={onSelect}
          onKeyDown={(e) => {
            if (e.nativeEvent.isComposing) return; // đang gõ dấu bằng bộ gõ
            if (e.key === "Tab" && !e.ctrlKey && !e.altKey) {
              if (onTab?.(e.shiftKey ? -1 : 1)) e.preventDefault();
            } else if (e.key === "Escape") {
              e.currentTarget.blur();
            }
          }}
          style={{ borderRadius: 6, fontSize: 13 }}
        />

        {/* Footer hiển thị điểm tin cậy & engine */}
        <div
          style={{
            display: "flex",
            justifyContent: "space-between",
            marginTop: 6,
            fontSize: 10,
            color: "var(--crt-muted)",
          }}
        >
          <span>Engine: {dialogue.ocr_engine}</span>
          {dialogue.ocr_engine !== "manual" && (dialogue.ocr_confidence ?? 1.0) < LOW_CONFIDENCE ? (
            <span style={{ color: "#d46b08", fontWeight: 600 }}>
              ⚠ Cần xem lại · Tin cậy: {Math.round((dialogue.ocr_confidence ?? 1.0) * 100)}%
            </span>
          ) : (
            <span>Tin cậy: {Math.round((dialogue.ocr_confidence ?? 1.0) * 100)}%</span>
          )}
        </div>
      </Card>
    </div>
  );
};

