import { Input, Modal, type InputRef } from "antd";
import { useRef, useState, type CSSProperties } from "react";

import { brokenImageSvg } from "../hooks/useMediaImage";
import type { Character, PanelDialogue } from "../types";

/** Dưới mức này thì nên xem lại người nói (giống ngưỡng của lời thoại) */
export const LOW_SPEAKER = 0.8;

const COLORS = [
  "#1890ff",
  "#eb2f96",
  "#52c41a",
  "#fa8c16",
  "#722ed1",
  "#13c2c2",
  "#f5222d",
  "#a0d911",
  "#2f54eb",
  "#faad14",
];
export const UNKNOWN_COLOR = "#8c8c8c";

export const characterColor = (id: number | null) =>
  id === null ? UNKNOWN_COLOR : COLORS[id % COLORS.length];

export const isSpoken = (d: { kind: string }) => d.kind === "speech" || d.kind === "thought";
export const isUnknownLine = (d: PanelDialogue) =>
  isSpoken(d) && d.speaker_character_id === null && !d.speaker_is_extra;
export const isDoubtfulLine = (d: PanelDialogue) =>
  isSpoken(d) &&
  d.speaker_character_id !== null &&
  d.speaker_assigned_by === "ai" &&
  (d.speaker_confidence ?? 0) < LOW_SPEAKER;

interface Crop {
  bbox_x: number;
  bbox_y: number;
  bbox_width: number;
  bbox_height: number;
}

/** Ảnh cắt vuông quanh một vùng, lấy thẳng từ ảnh khung bằng toạ độ. */
export function FaceCrop({
  url,
  panelWidth,
  panelHeight,
  box,
  size,
  style,
}: {
  url: string | null | undefined;
  panelWidth: number;
  panelHeight: number;
  box: Crop;
  size: number;
  style?: CSSProperties;
}) {
  const [failed, setFailed] = useState<string | null>(null);
  const side = Math.max(box.bbox_width, box.bbox_height) * 1.15;
  const scale = size / side;
  const broken = !url || failed === url;
  return (
    <div
      style={{
        position: "relative",
        width: size,
        height: size,
        overflow: "hidden",
        borderRadius: 8,
        background: "var(--crt-image-bg)",
        flexShrink: 0,
        ...style,
      }}
    >
      <img
        src={broken ? brokenImageSvg("Lỗi", size) : url}
        onError={() => setFailed(url ?? null)}
        alt=""
        loading="lazy"
        decoding="async"
        draggable={false}
        style={
          broken
            ? { width: size, height: size }
            : {
                position: "absolute",
                maxWidth: "none",
                width: panelWidth * scale,
                height: panelHeight * scale,
                left: -(box.bbox_x + box.bbox_width / 2 - side / 2) * scale,
                top: -(box.bbox_y + box.bbox_height / 2 - side / 2) * scale,
              }
        }
      />
    </div>
  );
}

export function CharacterAvatar({ character, size }: { character: Character; size: number }) {
  const face = character.avatar;
  if (face) {
    return (
      <FaceCrop
        url={face.image_url}
        panelWidth={face.panel_width}
        panelHeight={face.panel_height}
        box={face}
        size={size}
      />
    );
  }
  return (
    <div
      style={{
        width: size,
        height: size,
        borderRadius: 8,
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
        background: characterColor(character.id),
        color: "#fff",
        fontWeight: 700,
        fontSize: size / 2.4,
        flexShrink: 0,
      }}
    >
      {character.name.trim()[0]?.toUpperCase()}
    </div>
  );
}

/** Hỏi tên nhân vật mới. `onSubmit` báo lỗi (trùng tên) thì hộp vẫn mở để sửa. */
export function NewCharacterModal({
  open,
  title = "Nhân vật mới",
  optional = false,
  onSubmit,
  onClose,
}: {
  open: boolean;
  title?: string;
  /** Để trống được: máy tự đặt "Nhân vật N" */
  optional?: boolean;
  onSubmit: (name: string) => Promise<boolean>;
  onClose: () => void;
}) {
  const [name, setName] = useState("");
  const inputRef = useRef<InputRef>(null);
  const [busy, setBusy] = useState(false);
  const submit = async () => {
    if (busy || (!optional && !name.trim())) return;
    setBusy(true);
    const ok = await onSubmit(name.trim());
    setBusy(false);
    if (ok) onClose();
  };
  return (
    <Modal
      open={open}
      title={title}
      okText="Tạo"
      cancelText="Huỷ"
      onOk={() => void submit()}
      onCancel={onClose}
      confirmLoading={busy}
      okButtonProps={{ disabled: !optional && !name.trim() }}
      afterOpenChange={(shown) => (shown ? inputRef.current?.focus() : setName(""))}
      destroyOnClose
    >
      <Input
        ref={inputRef}
        maxLength={255}
        value={name}
        onChange={(e) => setName(e.target.value)}
        onPressEnter={() => void submit()}
        placeholder={optional ? "Tên nhân vật (có thể đặt sau)" : "Tên nhân vật"}
      />
    </Modal>
  );
}
