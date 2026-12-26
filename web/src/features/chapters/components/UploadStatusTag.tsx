import { Tag } from "antd";

export type UploadStatus = "waiting" | "uploading" | "done" | "error";

const CONFIG: Record<UploadStatus, { label: string; color: string }> = {
  done: { label: "Thành công", color: "success" },
  waiting: { label: "Chờ", color: "default" },
  error: { label: "Lỗi", color: "error" },
  uploading: { label: "Đang thêm", color: "processing" },
};

/** `activeLabel`: tên trạng thái đang xử lý, khi dùng cho việc khác upload (vd. "Đang đọc"). */
const labelOf = (status: UploadStatus, activeLabel?: string) =>
  (status === "uploading" && activeLabel) || CONFIG[status].label;

export function UploadStatusTag({
  status,
  activeLabel,
}: {
  status: UploadStatus;
  activeLabel?: string;
}) {
  return (
    <Tag color={CONFIG[status].color} style={{ margin: 0, alignSelf: "flex-start" }}>
      {labelOf(status, activeLabel)}
    </Tag>
  );
}

/** Đếm số ảnh theo từng trạng thái. */
export function UploadStatusSummary({
  statuses,
  activeLabel,
}: {
  statuses: UploadStatus[];
  activeLabel?: string;
}) {
  return (
    <span style={{ display: "inline-flex", gap: 6, flexWrap: "wrap" }}>
      {(Object.keys(CONFIG) as UploadStatus[]).map((key) => (
        <Tag key={key} color={CONFIG[key].color} style={{ margin: 0 }}>
          {labelOf(key, activeLabel)}: {statuses.filter((s) => s === key).length}
        </Tag>
      ))}
    </span>
  );
}
