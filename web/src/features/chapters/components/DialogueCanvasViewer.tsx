import {
  DeleteOutlined,
  PlusOutlined,
  ReloadOutlined,
  ScanOutlined,
  SyncOutlined,
  UndoOutlined,
  ZoomInOutlined,
  ZoomOutOutlined,
} from "@ant-design/icons";
import { Button, Checkbox, Space, Spin, Tooltip } from "antd";
import React, { useEffect, useRef, useState } from "react";

import { useMediaImage } from "../hooks/useMediaImage";

import type { DialogueKind, PanelDialogueItem } from "../types";

interface Props {
  imageUrl: string;
  /** Kích thước khung (pixel), để giữ sẵn chỗ khi ảnh chưa về */
  imageWidth: number;
  imageHeight: number;
  dialogues: PanelDialogueItem[];
  selectedIndex: number | null;
  /** Bong bóng cần làm sáng thêm (đang rê chuột ở danh sách câu thoại) */
  highlightIndex?: number | null;
  onSelectIndex: (index: number | null) => void;
  onAddDialogue: (newBox: { bbox_x: number; bbox_y: number; bbox_width: number; bbox_height: number }) => void;
  onUpdateDialogue?: (index: number, patch: Partial<PanelDialogueItem>) => void;
  onDeleteDialogue?: (index: number) => void;
  canEdit: boolean;
  onRescanPanel?: () => void;
  isRescanningPanel?: boolean;
  onRescanPage?: () => void;
  isRescanningPage?: boolean;
  pageNumber?: number;
  onOcrSelectedBox?: (index: number) => void;
  isOcrRunning?: boolean;
  autoOcrOnDraw?: boolean;
  onToggleAutoOcr?: (enabled: boolean) => void;
}

const KIND_COLORS: Record<DialogueKind, { border: string; bg: string; label: string }> = {
  speech: { border: "#52c41a", bg: "rgba(82, 196, 26, 0.22)", label: "Thoại" },
  thought: { border: "#1890ff", bg: "rgba(24, 144, 255, 0.22)", label: "Suy nghĩ" },
  narration: { border: "#fa8c16", bg: "rgba(250, 140, 22, 0.22)", label: "Dẫn truyện" },
  sfx: { border: "#8c8c8c", bg: "rgba(140, 140, 140, 0.22)", label: "SFX" },
};

export const DialogueCanvasViewer: React.FC<Props> = ({
  imageUrl,
  imageWidth,
  imageHeight,
  dialogues,
  selectedIndex,
  highlightIndex = null,
  onSelectIndex,
  onAddDialogue,
  onUpdateDialogue,
  onDeleteDialogue,
  canEdit,
  onRescanPanel,
  isRescanningPanel = false,
  onRescanPage,
  isRescanningPage = false,
  pageNumber,
  onOcrSelectedBox,
  isOcrRunning = false,
  autoOcrOnDraw = false,
  onToggleAutoOcr,
}) => {
  const containerRef = useRef<HTMLDivElement>(null);
  const imgRef = useRef<HTMLImageElement>(null);

  const [zoom, setZoom] = useState(1);
  const [naturalSize, setNaturalSize] = useState<{ width: number; height: number }>({
    width: 0,
    height: 0,
  });
  // Link rỗng (khung chưa có ảnh) thì không quay "đang tải" mãi
  const [imageLoading, setImageLoading] = useState(Boolean(imageUrl));
  const media = useMediaImage(imageUrl);

  useEffect(() => {
    setImageLoading(Boolean(imageUrl));
  }, [imageUrl]);

  // Chế độ vẽ bong bóng mới bằng chuột
  const [isDrawing, setIsDrawing] = useState(false);
  const [drawMode, setDrawMode] = useState(false);
  const [startPoint, setStartPoint] = useState<{ x: number; y: number } | null>(null);
  const [currentBox, setCurrentBox] = useState<{
    x: number;
    y: number;
    w: number;
    h: number;
  } | null>(null);

  // Kéo di chuyển vị trí bong bóng đã có
  const [draggingBoxIndex, setDraggingBoxIndex] = useState<number | null>(null);
  const [dragOffset, setDragOffset] = useState<{ offsetX: number; offsetY: number }>({
    offsetX: 0,
    offsetY: 0,
  });

  const handleBoxMouseDown = (e: React.MouseEvent, index: number) => {
    if (drawMode || !canEdit) return;
    e.stopPropagation();
    onSelectIndex(index);
    const coords = getRelativeCoords(e);
    const targetDlg = dialogues[index];
    if (!targetDlg) return;
    setDraggingBoxIndex(index);
    setDragOffset({
      offsetX: coords.x - targetDlg.bbox_x,
      offsetY: coords.y - targetDlg.bbox_y,
    });
  };

  const handleImageLoad = (e: React.SyntheticEvent<HTMLImageElement>) => {
    const target = e.currentTarget;
    setNaturalSize({ width: target.naturalWidth, height: target.naturalHeight });
    setImageLoading(false);
  };

  const handleZoomIn = () => setZoom((z) => Math.min(2.5, z + 0.2));
  const handleZoomOut = () => setZoom((z) => Math.max(0.4, z - 0.2));
  const handleResetZoom = () => setZoom(1);

  // Mouse event vẽ box mới & kéo di chuyển
  const getRelativeCoords = (e: React.MouseEvent) => {
    if (!imgRef.current) return { x: 0, y: 0 };
    const rect = imgRef.current.getBoundingClientRect();
    const scaleX = naturalSize.width / rect.width;
    const scaleY = naturalSize.height / rect.height;

    const x = Math.max(0, Math.min(naturalSize.width, (e.clientX - rect.left) * scaleX));
    const y = Math.max(0, Math.min(naturalSize.height, (e.clientY - rect.top) * scaleY));
    return { x: Math.round(x), y: Math.round(y) };
  };

  const handleMouseDown = (e: React.MouseEvent) => {
    if (!drawMode || !canEdit || imageLoading) return;
    const coords = getRelativeCoords(e);
    setIsDrawing(true);
    setStartPoint(coords);
    setCurrentBox({ x: coords.x, y: coords.y, w: 0, h: 0 });
  };

  const handleMouseMove = (e: React.MouseEvent) => {
    // 1. Kéo di chuyển vị trí bong bóng
    if (draggingBoxIndex !== null && onUpdateDialogue) {
      const coords = getRelativeCoords(e);
      const targetDlg = dialogues[draggingBoxIndex];
      if (targetDlg && naturalSize.width > 0 && naturalSize.height > 0) {
        const newX = Math.max(
          0,
          Math.min(naturalSize.width - targetDlg.bbox_width, coords.x - dragOffset.offsetX)
        );
        const newY = Math.max(
          0,
          Math.min(naturalSize.height - targetDlg.bbox_height, coords.y - dragOffset.offsetY)
        );
        onUpdateDialogue(draggingBoxIndex, { bbox_x: Math.round(newX), bbox_y: Math.round(newY) });
      }
      return;
    }

    // 2. Kéo vẽ bong bóng mới
    if (!isDrawing || !startPoint) return;
    const coords = getRelativeCoords(e);
    const x = Math.min(startPoint.x, coords.x);
    const y = Math.min(startPoint.y, coords.y);
    const w = Math.abs(coords.x - startPoint.x);
    const h = Math.abs(coords.y - startPoint.y);
    setCurrentBox({ x, y, w, h });
  };

  const handleMouseUp = () => {
    if (draggingBoxIndex !== null) {
      setDraggingBoxIndex(null);
    }
    if (!isDrawing || !currentBox) return;
    setIsDrawing(false);
    setStartPoint(null);

    if (currentBox.w > 15 && currentBox.h > 15) {
      onAddDialogue({
        bbox_x: currentBox.x,
        bbox_y: currentBox.y,
        bbox_width: currentBox.w,
        bbox_height: currentBox.h,
      });
      setDrawMode(false);
    }
    setCurrentBox(null);
  };

  // Tính scale hiển thị
  const scale = zoom;

  return (
    <div
      style={{
        display: "flex",
        flexDirection: "column",
        height: "100%",
        background: "var(--crt-canvas)",
        borderRadius: 12,
        overflow: "hidden",
        border: "1px solid var(--crt-border)",
      }}
    >
      {/* Toolbar */}
      <div
        style={{
          display: "flex",
          justifyContent: "space-between",
          alignItems: "center",
          padding: "6px 12px",
          minHeight: 48,
          boxSizing: "border-box",
          background: "var(--crt-surface)",
          borderBottom: "1px solid var(--crt-border)",
          flexWrap: "wrap",
          gap: 8,
        }}
      >
        <Space size="small">
          <Tooltip title="Thu nhỏ">
            <Button size="small" icon={<ZoomOutOutlined />} onClick={handleZoomOut} />
          </Tooltip>
          <span style={{ fontSize: 12, fontWeight: 600, minWidth: 40, textAlign: "center" }}>
            {Math.round(zoom * 100)}%
          </span>
          <Tooltip title="Phóng to">
            <Button size="small" icon={<ZoomInOutlined />} onClick={handleZoomIn} />
          </Tooltip>
          <Tooltip title="Kích thước gốc">
            <Button size="small" icon={<UndoOutlined />} onClick={handleResetZoom} />
          </Tooltip>
        </Space>

        {canEdit && (
          <Space size={6} wrap>
            {onRescanPage && (
              <Tooltip title={`Quét lại nhận diện OCR cho toàn bộ Trang ${pageNumber ?? ""}`}>
                <Button
                  size="small"
                  icon={<SyncOutlined spin={isRescanningPage} />}
                  loading={isRescanningPage}
                  onClick={onRescanPage}
                >
                  Quét lại trang
                </Button>
              </Tooltip>
            )}
            {onRescanPanel && (
              <Tooltip title="Chỉ quét lại bong bóng thoại & nhận diện chữ trong khung này">
                <Button
                  size="small"
                  icon={<ReloadOutlined spin={isRescanningPanel} />}
                  loading={isRescanningPanel}
                  onClick={onRescanPanel}
                >
                  Quét lại chữ
                </Button>
              </Tooltip>
            )}
            {canEdit && selectedIndex !== null && onOcrSelectedBox && dialogues[selectedIndex] && (
              <Tooltip title={`Chạy OCR quét chữ cho Bong bóng #${dialogues[selectedIndex].dialogue_order}`}>
                <Button
                  size="small"
                  type="primary"
                  icon={<ScanOutlined spin={isOcrRunning} />}
                  loading={isOcrRunning}
                  onClick={() => onOcrSelectedBox(selectedIndex)}
                  style={{ background: "#722ed1", borderColor: "#722ed1" }}
                >
                  Quét chữ #{dialogues[selectedIndex].dialogue_order}
                </Button>
              </Tooltip>
            )}
            {canEdit && selectedIndex !== null && onDeleteDialogue && dialogues[selectedIndex] && (
              <Tooltip title={`Xóa bong bóng #${dialogues[selectedIndex].dialogue_order} nếu là lời thoại thừa`}>
                <Button
                  size="small"
                  danger
                  icon={<DeleteOutlined />}
                  onClick={() => onDeleteDialogue(selectedIndex)}
                >
                  Xoá #{dialogues[selectedIndex].dialogue_order}
                </Button>
              </Tooltip>
            )}
            <Button
              size="small"
              type={drawMode ? "primary" : "default"}
              icon={<PlusOutlined />}
              onClick={() => {
                setDrawMode(!drawMode);
                onSelectIndex(null);
              }}
              style={
                drawMode
                  ? { background: "#fa8c16", borderColor: "#fa8c16" }
                  : undefined
              }
            >
              {drawMode ? "Đang vẽ box... (kéo chuột)" : "Vẽ thêm bong bóng"}
            </Button>
            {canEdit && onToggleAutoOcr && (
              <Tooltip title="Tự động quét OCR nhận diện chữ ngay khi bạn vừa thả chuột vẽ xong bong bóng">
                <span
                  onClick={() => onToggleAutoOcr(!autoOcrOnDraw)}
                  style={{
                    fontSize: 11,
                    color: autoOcrOnDraw ? "var(--crt-green)" : "var(--crt-muted)",
                    display: "inline-flex",
                    alignItems: "center",
                    gap: 4,
                    cursor: "pointer",
                    userSelect: "none",
                    marginLeft: 4,
                  }}
                >
                  <Checkbox
                    checked={autoOcrOnDraw}
                    onChange={(e) => onToggleAutoOcr(e.target.checked)}
                  />
                  Tự quét khi vẽ
                </span>
              </Tooltip>
            )}
          </Space>
        )}
      </div>

      {/* Canvas Viewport */}
      <div
        ref={containerRef}
        style={{
          flex: 1,
          overflow: "auto",
          display: "flex",
          alignItems: "center",
          justifyContent: "center",
          padding: 24,
          cursor: drawMode ? "crosshair" : "default",
          userSelect: "none",
        }}
        onMouseDown={handleMouseDown}
        onMouseMove={handleMouseMove}
        onMouseUp={handleMouseUp}
      >
        <div
          style={{
            position: "relative",
            transform: `scale(${scale})`,
            transformOrigin: "center center",
            transition: isDrawing ? "none" : "transform 0.1s ease",
            boxShadow: "0 8px 30px rgba(0,0,0,0.6)",
            borderRadius: 6,
            overflow: "hidden",
            lineHeight: 0,
            minWidth: media.failed ? 320 : 60,
            minHeight: media.failed ? 220 : 60,
          }}
        >
          {/* Ảnh khung lỗi / không có link: báo rõ + cho thử lại (xin link mới) */}
          {media.failed && (
            <div
              style={{
                position: "absolute",
                inset: 0,
                display: "flex",
                flexDirection: "column",
                alignItems: "center",
                justifyContent: "center",
                gap: 10,
                padding: 16,
                background: "var(--crt-elevated)",
                color: "var(--crt-text)",
                zIndex: 21,
                lineHeight: 1.5,
                textAlign: "center",
              }}
            >
              <div style={{ fontWeight: 600, color: "var(--crt-red-soft)" }}>Không tải được ảnh khung</div>
              <div style={{ fontSize: 12 }}>
                {imageUrl
                  ? "Link ảnh hết hạn, mất kết nối, hoặc ảnh không còn trên Google Drive."
                  : "Khung này chưa có ảnh."}
              </div>
              {imageUrl && (
                <Button
                  size="small"
                  icon={<ReloadOutlined />}
                  onClick={(e) => {
                    e.stopPropagation();
                    setImageLoading(true);
                    media.retry();
                  }}
                >
                  Thử lại
                </Button>
              )}
            </div>
          )}
          {/* Đang tải ảnh khung: khung chờ đúng tỉ lệ ảnh, để ảnh về không làm giật bố cục */}
          {imageLoading && !media.failed && (
            <div
              className="crt-img-loading"
              style={{
                width: `min(${imageWidth}px, calc(75vh * ${imageWidth / Math.max(1, imageHeight)}))`,
                aspectRatio: `${imageWidth} / ${imageHeight}`,
                display: "flex",
                alignItems: "center",
                justifyContent: "center",
              }}
            >
              <Spin />
            </div>
          )}

          {/* Ảnh Panel */}
          <img
            ref={imgRef}
            src={media.src}
            alt="Panel Preview"
            decoding="async"
            onLoad={(e) => {
              handleImageLoad(e);
              media.onLoad();
            }}
            onError={() => {
              setImageLoading(false);
              media.onError();
            }}
            style={{
              display: imageLoading && !media.failed ? "none" : "block",
              maxWidth: "100%",
              maxHeight: "75vh",
              objectFit: "contain",
              pointerEvents: "none",
            }}
          />

          {/* Lớp hiển thị các khung bong bóng thoại */}
          {!imageLoading && naturalSize.width > 0 &&
            dialogues.map((d, index) => {
              const isSelected = selectedIndex === index;
              const isLit = isSelected || highlightIndex === index;
              const kindConf = KIND_COLORS[d.kind] || KIND_COLORS.speech;

              // Quy đổi toạ độ pixel gốc sang tỷ lệ % của ảnh
              const leftPct = (d.bbox_x / naturalSize.width) * 100;
              const topPct = (d.bbox_y / naturalSize.height) * 100;
              const widthPct = (d.bbox_width / naturalSize.width) * 100;
              const heightPct = (d.bbox_height / naturalSize.height) * 100;

              return (
                <div
                  key={d.id || `dlg-${index}`}
                  onClick={(e) => {
                    e.stopPropagation();
                    if (!drawMode) onSelectIndex(index);
                  }}
                  onMouseDown={(e) => {
                    if (!drawMode && canEdit) {
                      handleBoxMouseDown(e, index);
                    }
                  }}
                  style={{
                    position: "absolute",
                    left: `${leftPct}%`,
                    top: `${topPct}%`,
                    width: `${widthPct}%`,
                    height: `${heightPct}%`,
                    border: `2px ${d.kind === "thought" ? "dashed" : "solid"} ${
                      isLit ? "#fff" : kindConf.border
                    }`,
                    background: isLit ? "rgba(255, 255, 255, 0.28)" : kindConf.bg,
                    boxShadow: isLit
                      ? `0 0 0 2px ${kindConf.border}, 0 0 15px rgba(255,255,255,0.8)`
                      : "0 2px 6px rgba(0,0,0,0.4)",
                    borderRadius: d.kind === "thought" ? 14 : d.kind === "narration" ? 4 : 8,
                    cursor: drawMode
                      ? "crosshair"
                      : canEdit
                      ? draggingBoxIndex === index
                        ? "grabbing"
                        : "move"
                      : "pointer",
                    userSelect: "none",
                    zIndex: isSelected ? 10 : 2,
                    boxSizing: "border-box",
                  }}
                >
                  {/* Badge số thứ tự & loại thoại */}
                  <div
                    style={{
                      position: "absolute",
                      top: -10,
                      left: -2,
                      background: kindConf.border,
                      color: "#fff",
                      fontSize: 10,
                      fontWeight: 700,
                      padding: "1px 5px",
                      borderRadius: 4,
                      boxShadow: "0 2px 4px rgba(0,0,0,0.5)",
                      whiteSpace: "nowrap",
                      pointerEvents: "none",
                    }}
                  >
                    #{d.dialogue_order} {kindConf.label}
                  </div>

                  {/* Nút xóa nhanh góc trên bên phải khi được chọn */}
                  {isSelected && canEdit && onDeleteDialogue && (
                    <div
                      onClick={(e) => {
                        e.stopPropagation();
                        onDeleteDialogue(index);
                      }}
                      onMouseDown={(e) => e.stopPropagation()}
                      style={{
                        position: "absolute",
                        top: -8,
                        right: -8,
                        background: "#ff4d4f",
                        color: "#fff",
                        width: 18,
                        height: 18,
                        borderRadius: "50%",
                        display: "flex",
                        alignItems: "center",
                        justifyContent: "center",
                        fontSize: 10,
                        fontWeight: "bold",
                        cursor: "pointer",
                        boxShadow: "0 2px 4px rgba(0,0,0,0.5)",
                        zIndex: 25,
                      }}
                      title="Xóa bong bóng lời thoại này"
                    >
                      ✕
                    </div>
                  )}
                </div>
              );
            })}

          {/* Khung xem trước khi đang kéo chuột vẽ */}
          {isDrawing && currentBox && naturalSize.width > 0 && (
            <div
              style={{
                position: "absolute",
                left: `${(currentBox.x / naturalSize.width) * 100}%`,
                top: `${(currentBox.y / naturalSize.height) * 100}%`,
                width: `${(currentBox.w / naturalSize.width) * 100}%`,
                height: `${(currentBox.h / naturalSize.height) * 100}%`,
                border: "2px dashed #fa8c16",
                background: "rgba(250, 140, 22, 0.25)",
                pointerEvents: "none",
                borderRadius: 6,
                zIndex: 20,
              }}
            />
          )}
        </div>
      </div>
    </div>
  );
};
