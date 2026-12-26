import { keepPreviousData, useQuery } from "@tanstack/react-query";

import { auditLogsApi } from "../api/auditLogsApi";
import type { AuditLogListParams } from "../types";

const AUDIT_LOGS_KEY = ["audit-logs"] as const;

export function useAuditLogList(params: AuditLogListParams) {
  return useQuery({
    queryKey: [...AUDIT_LOGS_KEY, "list", params],
    queryFn: () => auditLogsApi.list(params),
    placeholderData: keepPreviousData,
    // Log mới có liên tục: mở trang / đổi bộ lọc là hỏi lại
    staleTime: 0,
  });
}

/** Danh mục nhóm + hành động cho ô lọc; chỉ đổi khi Main lên bản mới. */
export function useAuditCatalog() {
  return useQuery({
    queryKey: [...AUDIT_LOGS_KEY, "catalog"],
    queryFn: auditLogsApi.catalog,
    staleTime: Infinity,
  });
}
