import { App, Alert, Button, Progress, Upload } from "antd";
import { useEffect } from "react";
import { useBlocker } from "react-router-dom";

import type { ImageUpload, UploadItem } from "../hooks/useImageUpload";

/** Thanh tiến độ + nút Tiếp tục / Huỷ. Hỏi lại khi chuyển trang lúc đang tải. */
export function UploadProgress({
  upload,
  onCancel,
}: {
  upload: ImageUpload;
  onCancel: () => void;
}) {
  const { modal } = App.useApp();
  const { phase, phaseRef, items, done, percent, failure } = upload;

  // Hết phiên đăng nhập thì cho đi luôn
  const blocker = useBlocker(
    ({ nextLocation, currentLocation }) =>
      phaseRef.current !== "idle" &&
      nextLocation.pathname !== currentLocation.pathname &&
      nextLocation.pathname !== "/login",
  );
  useEffect(() => {
    if (blocker.state !== "blocked") return;
    const dialog = modal.confirm({
      title: "Đang tải ảnh, rời đi sẽ huỷ",
      content: "Các ảnh của lần tải này sẽ bị bỏ. Ảnh có sẵn trong chapter không bị ảnh hưởng.",
      okText: "Rời đi và huỷ",
      cancelText: "Ở lại",
      okButtonProps: { danger: true },
      onOk: () => blocker.proceed(),
      onCancel: () => blocker.reset(),
    });
    return () => dialog.destroy();
  }, [blocker, modal]);

  if (phase === "idle") return null;
  const paused = phase === "paused";
  const text =
    phase === "finishing"
      ? "Đang hoàn tất..."
      : `Đã lưu ${done}/${items.length} ảnh lên Google Drive`;
  return (
    <Alert
      style={{ marginBottom: 20 }}
      type={paused ? "warning" : "info"}
      showIcon
      message={
        <div>
          <div style={{ fontWeight: 600 }}>{paused ? `Tạm dừng. ${text}` : text}</div>
          {paused && failure && <div>{failure}</div>}
          <Progress percent={percent} status={paused ? "normal" : "active"} strokeColor="#52c41a" />
        </div>
      }
      action={
        <div style={{ display: "flex", gap: 8 }}>
          {paused && (
            <Button
              type="primary"
              disabled={!upload.canContinue}
              title={upload.canContinue ? undefined : "Hãy thay hoặc bỏ các ảnh lỗi trước"}
              onClick={() => void upload.run({ retryFailed: true })}
            >
              Tiếp tục
            </Button>
          )}
          <Button danger disabled={phase === "finishing"} onClick={onCancel}>
            Huỷ tải ảnh
          </Button>
        </div>
      }
    />
  );
}

/** Lý do lỗi của 1 ảnh và 3 cách xử lý. */
export function UploadItemError({ item, upload }: { item: UploadItem; upload: ImageUpload }) {
  if (item.status !== "error") return null;
  return (
    <div style={{ fontSize: 12 }}>
      <div style={{ color: "var(--crt-red-soft)", margin: "4px 0" }}>{item.error}</div>
      <div style={{ display: "flex", gap: 4, flexWrap: "wrap" }}>
        <Upload
          accept=".png,.jpg,.jpeg,.webp"
          showUploadList={false}
          beforeUpload={(file) => {
            upload.replace(item.id, file);
            return false;
          }}
        >
          <Button size="small" type="primary">
            Thay ảnh
          </Button>
        </Upload>
        {!item.invalid && (
          <Button size="small" onClick={() => upload.retry(item.id)}>
            Thử lại
          </Button>
        )}
        <Button size="small" danger onClick={() => upload.remove(item.id)}>
          Bỏ ảnh này
        </Button>
      </div>
    </div>
  );
}
