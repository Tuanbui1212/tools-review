import { ROLE_LABELS, RoleTag, type SystemRole } from "@crt/shared";
import { Tag } from "antd";

import { ACTOR_TYPES } from "../lib/labels";
import type { AuditLog } from "../types";

/** Người thực hiện: tài khoản kèm vai trò lúc đó; batch / worker / hệ thống có nhãn riêng. */
export function AuditActor({ log }: { log: AuditLog }) {
  const type = ACTOR_TYPES[log.actor_type] ?? { label: log.actor_type, color: "default" };
  const hasRole = log.actor_type === "user" && log.actor_role && log.actor_role in ROLE_LABELS;
  return (
    <div style={{ display: "flex", flexDirection: "column", alignItems: "flex-start", gap: 4 }}>
      {log.actor_name && (
        <span style={{ fontWeight: 600, overflowWrap: "anywhere" }}>{log.actor_name}</span>
      )}
      {hasRole ? (
        <RoleTag role={log.actor_role as SystemRole} />
      ) : (
        <Tag color={type.color} style={{ margin: 0 }}>
          {type.label}
        </Tag>
      )}
    </div>
  );
}
