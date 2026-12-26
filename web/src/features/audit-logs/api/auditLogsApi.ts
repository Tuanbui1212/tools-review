import { http } from "@crt/shared";

import type { AuditCatalog, AuditLogListParams, AuditLogPage } from "../types";

export const auditLogsApi = {
  list: (params: AuditLogListParams) => http.get<AuditLogPage>("/v1/audit-logs", params),
  catalog: () => http.get<AuditCatalog>("/v1/audit-logs/catalog"),
};
