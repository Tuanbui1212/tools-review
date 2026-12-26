import type { Page } from "@crt/shared";

export type AuditActorType = "user" | "anonymous" | "worker" | "batch" | "system";
export type AuditResult = "success" | "failed" | "warning";

export interface AuditLog {
  id: number;
  created_at: string;
  actor_type: AuditActorType;
  actor_id: number | null;
  actor_name: string | null;
  actor_role: string | null;
  category: string;
  category_label: string;
  action: string;
  action_label: string;
  result: AuditResult;
  status_code: number | null;
  error_code: string | null;
  target_type: string | null;
  target_id: string | null;
  target_name: string | null;
  project_id: number | null;
  project_name: string | null;
  chapter_id: number | null;
  message: string;
  detail: Record<string, unknown> | null;
  ip: string | null;
  client: string | null;
  request_id: string | null;
}

export type AuditLogPage = Page<AuditLog>;

export type AuditLogFilters = {
  q?: string;
  category?: string;
  action?: string;
  result?: AuditResult;
  actor_type?: AuditActorType;
  /** ISO 8601 kèm múi giờ; Main lấy cả hai đầu. */
  date_from?: string;
  date_to?: string;
};

export type AuditLogListParams = AuditLogFilters & { page: number; page_size: number };

export interface AuditCatalog {
  categories: { value: string; label: string }[];
  actions: { value: string; label: string; category: string }[];
}
