import { MinusOutlined, PlusOutlined } from "@ant-design/icons";
import { Button, Space } from "antd";
import { useRef, useState, type PointerEvent, type ReactNode } from "react";

import { useMediaImage } from "../hooks/useMediaImage";
import type { AppearanceItem, ChapterPanel, PanelDialogue } from "../types";
import { characterColor } from "./characterUi";

export interface DraftBox extends AppearanceItem {
  /** id thật, hoặc số âm khi vừa vẽ */
  key: number;
  source: "ai" | "user";
}

type Rect = Pick<DraftBox, "bbox_x" | "bbox_y" | "bbox_width" | "bbox_height">;
type Drag = { mode: "draw" | "move" | "resize"; key?: number; x: number; y: number; from: Rect };

const MIN_SIDE = 10;
const clamp = (v: number, max: number) => Math.round(Math.max(0, Math.min(max, v)));

/** Ảnh khung với các vùng nhân vật, bong bóng thoại và đường nối tới người nói. */
export function CharacterCanvas({
  panel,
  boxes,
  lines,
  nameOf,
  selectedBox,
  selectedLine,
  speakerId,
  canEdit,
  drawing,
  onSelectBox,
  onSelectLine,
  onChangeBox,
  onDraw,
  toolbar,
}: {
  panel: ChapterPanel;
  boxes: DraftBox[];
  lines: PanelDialogue[];
  nameOf: (id: number | null) => string;
  selectedBox: number | null;
  selectedLine: number | null;
  /** Người nói của câu đang chọn */
  speakerId: number | null;
  canEdit: boolean;
  drawing: boolean;
  onSelectBox: (key: number | null) => void;
  onSelectLine: (id: number) => void;
  onChangeBox: (key: number, rect: Rect) => void;
  onDraw: (rect: Rect) => void;
  toolbar?: ReactNode;
}) {
  const media = useMediaImage(panel.image_url);
  const stageRef = useRef<HTMLDivElement>(null);
  const [zoom, setZoom] = useState(1);
  const [drag, setDrag] = useState<Drag | null>(null);
  const [drawn, setDrawn] = useState<Rect | null>(null);
  const W = Math.max(1, panel.bbox_width);
  const H = Math.max(1, panel.bbox_height);

  const point = (e: PointerEvent) => {
    const r = stageRef.current!.getBoundingClientRect();
    return {
      x: clamp(((e.clientX - r.left) / r.width) * W, W),
      y: clamp(((e.clientY - r.top) / r.height) * H, H),
    };
  };
  const start = (e: PointerEvent, mode: Drag["mode"], box?: DraftBox) => {
    if (!canEdit || e.button !== 0) return;
    e.stopPropagation();
    e.preventDefault();
    stageRef.current?.setPointerCapture(e.pointerId);
    const p = point(e);
    const from = box ?? { bbox_x: p.x, bbox_y: p.y, bbox_width: 0, bbox_height: 0 };
    setDrag({ mode, key: box?.key, ...p, from });
  };
  const move = (e: PointerEvent) => {
    if (!drag) return;
    const p = point(e);
    const { from } = drag;
    if (drag.mode === "draw") {
      setDrawn({
        bbox_x: Math.min(drag.x, p.x),
        bbox_y: Math.min(drag.y, p.y),
        bbox_width: Math.abs(p.x - drag.x),
        bbox_height: Math.abs(p.y - drag.y),
      });
      return;
    }
    const dx = p.x - drag.x;
    const dy = p.y - drag.y;
    if (!dx && !dy) return;
    const { bbox_x, bbox_y, bbox_width, bbox_height } = from;
    onChangeBox(
      drag.key!,
      drag.mode === "move"
        ? {
            bbox_x: clamp(bbox_x + dx, W - bbox_width),
            bbox_y: clamp(bbox_y + dy, H - bbox_height),
            bbox_width,
            bbox_height,
          }
        : {
            bbox_x,
            bbox_y,
            bbox_width: Math.max(MIN_SIDE, clamp(bbox_width + dx, W - bbox_x)),
            bbox_height: Math.max(MIN_SIDE, clamp(bbox_height + dy, H - bbox_y)),
          },
    );
  };
  const end = () => {
    if (drag?.mode === "draw" && drawn) {
      if (drawn.bbox_width >= MIN_SIDE && drawn.bbox_height >= MIN_SIDE) onDraw(drawn);
    }
    setDrag(null);
    setDrawn(null);
  };

  const place = (r: Rect) => ({
    position: "absolute" as const,
    left: `${(r.bbox_x / W) * 100}%`,
    top: `${(r.bbox_y / H) * 100}%`,
    width: `${(r.bbox_width / W) * 100}%`,
    height: `${(r.bbox_height / H) * 100}%`,
    boxSizing: "border-box" as const,
  });
  const center = (r: Rect) => [r.bbox_x + r.bbox_width / 2, r.bbox_y + r.bbox_height / 2];

  const line = lines.find((d) => d.id === selectedLine);
  const [lx, ly] = line ? center(line) : [0, 0];
  const speakerBox =
    line && speakerId !== null
      ? boxes
          .filter((b) => b.character_id === speakerId && !b.is_ignored)
          .map((b) => ({ at: center(b), far: Math.hypot(center(b)[0] - lx, center(b)[1] - ly) }))
          .sort((a, b) => a.far - b.far)[0]
      : undefined;

  return (
    <div
      style={{
        display: "flex",
        flexDirection: "column",
        height: "100%",
        overflow: "hidden",
        background: "var(--crt-canvas)",
        border: "1px solid var(--crt-border)",
        borderRadius: 12,
      }}
    >
      <div
        style={{
          display: "flex",
          justifyContent: "space-between",
          alignItems: "center",
          flexWrap: "wrap",
          gap: 8,
          minHeight: 48,
          padding: "6px 12px",
          background: "var(--crt-surface)",
          borderBottom: "1px solid var(--crt-border)",
        }}
      >
        <Space size="small">
          <Button
            size="small"
            aria-label="Thu nhỏ"
            icon={<MinusOutlined />}
            onClick={() => setZoom((z) => Math.max(0.5, z - 0.25))}
          />
          <span style={{ fontSize: 12, fontWeight: 600 }}>{Math.round(zoom * 100)}%</span>
          <Button
            size="small"
            aria-label="Phóng to"
            icon={<PlusOutlined />}
            onClick={() => setZoom((z) => Math.min(3, z + 0.25))}
          />
        </Space>
        {toolbar}
      </div>
      <div style={{ flex: 1, overflow: "auto", padding: 24, display: "flex" }}>
        <div
          ref={stageRef}
          onPointerDown={(e) => {
            if (drawing) start(e, "draw");
            else onSelectBox(null);
          }}
          onPointerMove={move}
          onPointerUp={end}
          onPointerCancel={end}
          className={media.loading ? "crt-img-loading" : undefined}
          style={{
            position: "relative",
            margin: "auto",
            flexShrink: 0,
            width: `calc(min(100%, (100vh - 380px) * ${W / H}) * ${zoom})`,
            aspectRatio: `${W} / ${H}`,
            cursor: drawing ? "crosshair" : "default",
            userSelect: "none",
            touchAction: "none",
          }}
        >
          {media.failed ? (
            <div
              style={{
                position: "absolute",
                inset: 0,
                display: "flex",
                flexDirection: "column",
                gap: 8,
                alignItems: "center",
                justifyContent: "center",
                background: "var(--crt-elevated)",
              }}
            >
              Không tải được ảnh khung
              <Button size="small" onClick={media.retry}>
                Thử lại
              </Button>
            </div>
          ) : (
            <img
              src={media.src}
              onLoad={media.onLoad}
              onError={media.onError}
              alt={`Khung ${panel.panel_number}`}
              draggable={false}
              style={{ position: "absolute", inset: 0, width: "100%", height: "100%" }}
            />
          )}

          {lines.map((d) => {
            const active = d.id === selectedLine;
            return (
              <div
                key={`line-${d.id}`}
                onPointerDown={(e) => {
                  if (drawing) return;
                  e.stopPropagation();
                  onSelectLine(d.id);
                }}
                style={{
                  ...place(d),
                  border: active ? "2px solid #ff6a2b" : "1px dashed rgba(90, 90, 110, 0.75)",
                  background: active ? "rgba(255, 106, 43, 0.16)" : "transparent",
                  borderRadius: 10,
                  cursor: drawing ? "crosshair" : "pointer",
                  zIndex: 1,
                }}
              >
                <span style={{ ...BADGE, background: active ? "#d4480b" : "#5a5a6e", right: -2 }}>
                  #{d.dialogue_order}
                </span>
              </div>
            );
          })}

          {speakerBox && (
            <svg
              viewBox={`0 0 ${W} ${H}`}
              preserveAspectRatio="none"
              style={{
                position: "absolute",
                inset: 0,
                width: "100%",
                height: "100%",
                pointerEvents: "none",
                zIndex: 5,
              }}
            >
              <line
                x1={lx}
                y1={ly}
                x2={speakerBox.at[0]}
                y2={speakerBox.at[1]}
                stroke="#ff6a2b"
                strokeWidth={3}
                strokeDasharray="8 5"
                vectorEffect="non-scaling-stroke"
              />
            </svg>
          )}

          {boxes.map((b) => {
            const active = b.key === selectedBox;
            const color = b.is_ignored ? "#8c8c8c" : characterColor(b.character_id);
            return (
              <div
                key={b.key}
                onPointerDown={(e) => {
                  if (drawing) return;
                  e.stopPropagation();
                  onSelectBox(b.key);
                  start(e, "move", b);
                }}
                style={{
                  ...place(b),
                  border: `${active ? 3 : 2}px ${b.is_ignored || b.character_id === null ? "dashed" : "solid"} ${color}`,
                  boxShadow: active ? "0 0 0 2px #fff, 0 0 12px rgba(0,0,0,0.5)" : undefined,
                  opacity: b.is_ignored && !active ? 0.55 : 1,
                  borderRadius: 4,
                  cursor: drawing ? "crosshair" : canEdit ? "move" : "pointer",
                  zIndex: active ? 4 : 3,
                }}
              >
                <span style={{ ...BADGE, background: color, left: -2 }}>
                  {b.is_ignored ? "Bỏ qua" : nameOf(b.character_id)}
                </span>
                {active && canEdit && (
                  <div
                    onPointerDown={(e) => start(e, "resize", b)}
                    title="Kéo để đổi kích thước"
                    style={{
                      position: "absolute",
                      right: -7,
                      bottom: -7,
                      width: 14,
                      height: 14,
                      background: "#fff",
                      border: `2px solid ${color}`,
                      borderRadius: 3,
                      cursor: "nwse-resize",
                    }}
                  />
                )}
              </div>
            );
          })}
          {drawn && (
            <div
              style={{ ...place(drawn), border: "2px dashed #fa8c16", pointerEvents: "none", zIndex: 6 }}
            />
          )}
        </div>
      </div>
    </div>
  );
}

const BADGE = {
  position: "absolute",
  bottom: "100%",
  maxWidth: 140,
  overflow: "hidden",
  textOverflow: "ellipsis",
  whiteSpace: "nowrap",
  padding: "1px 5px",
  borderRadius: 4,
  color: "#fff",
  fontSize: 11,
  fontWeight: 700,
  lineHeight: 1.4,
  pointerEvents: "none",
} as const;
