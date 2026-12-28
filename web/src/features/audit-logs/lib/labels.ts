import type { AuditActorType, AuditResult } from "../types";

export const ACTOR_TYPES: Record<AuditActorType, { label: string; color: string }> = {
  user: { label: "Người dùng", color: "blue" },
  batch: { label: "Batch", color: "purple" },
  worker: { label: "Worker", color: "cyan" },
  system: { label: "Hệ thống", color: "geekblue" },
  anonymous: { label: "Không xác định", color: "default" },
};

export const RESULTS: Record<AuditResult, { label: string; color: string }> = {
  success: { label: "Thành công", color: "success" },
  failed: { label: "Thất bại", color: "error" },
  warning: { label: "Cảnh báo", color: "warning" },
};

const TARGET_TYPES: Record<string, string> = {
  user: "Tài khoản",
  project: "Dự án",
  chapter: "Chapter",
  page: "Trang",
  panel: "Khung tranh",
  dialogue: "Lời thoại",
  glossary: "Từ điển",
  character: "Nhân vật",
  task: "Tác vụ",
  storage: "Kho lưu trữ",
};

export function targetTypeLabel(type: string): string {
  return TARGET_TYPES[type] ?? type;
}

export function formatTime(iso: string): string {
  return new Date(iso).toLocaleString("vi-VN");
}
