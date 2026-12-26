import { Descriptions, Drawer } from "antd";

import { formatTime, targetTypeLabel } from "../lib/labels";
import type { AuditLog } from "../types";
import { AuditActor } from "./AuditActor";
import { AuditResultTag } from "./AuditResultTag";

function withId(name: string | null, id: number | string | null): string {
  if (name && id !== null) return `${name} (ID: ${id})`;
  return name ?? (id !== null ? `ID: ${id}` : "—");
}

export function AuditLogDrawer({ log, onClose }: { log: AuditLog | null; onClose(): void }) {
  return (
    <Drawer title="Chi tiết hoạt động" width={560} open={log !== null} onClose={onClose}>
      {log && (
        <Descriptions
          column={1}
          size="small"
          bordered
          labelStyle={{ width: 130 }}
          contentStyle={{ overflowWrap: "anywhere" }}
        >
          <Descriptions.Item label="Mã log">{log.id}</Descriptions.Item>
          <Descriptions.Item label="Thời gian">{formatTime(log.created_at)}</Descriptions.Item>
          <Descriptions.Item label="Tài khoản">
            <AuditActor log={log} />
            {log.actor_id !== null && <div className="crt-muted">ID: {log.actor_id}</div>}
          </Descriptions.Item>
          <Descriptions.Item label="Nhóm">{log.category_label}</Descriptions.Item>
          <Descriptions.Item label="Hành động">
            {log.action_label} <span className="crt-muted">({log.action})</span>
          </Descriptions.Item>
          <Descriptions.Item label="Nội dung">
            <span style={{ whiteSpace: "pre-wrap" }}>{log.message}</span>
          </Descriptions.Item>
          <Descriptions.Item label="Kết quả">
            <AuditResultTag log={log} />
          </Descriptions.Item>
          <Descriptions.Item label="Mã HTTP">{log.status_code ?? "—"}</Descriptions.Item>
          <Descriptions.Item label="Đối tượng">
            {log.target_type
              ? `${targetTypeLabel(log.target_type)}: ${withId(log.target_name, log.target_id)}`
              : "—"}
          </Descriptions.Item>
          <Descriptions.Item label="Dự án">
            {withId(log.project_name, log.project_id)}
          </Descriptions.Item>
          <Descriptions.Item label="Chapter">{withId(null, log.chapter_id)}</Descriptions.Item>
          <Descriptions.Item label="Địa chỉ IP">{log.ip ?? "—"}</Descriptions.Item>
          <Descriptions.Item label="Ứng dụng">{log.client ?? "—"}</Descriptions.Item>
          <Descriptions.Item label="Mã request">{log.request_id ?? "—"}</Descriptions.Item>
          <Descriptions.Item label="Chi tiết">
            {log.detail ? (
              <pre style={{ margin: 0, fontSize: 12, whiteSpace: "pre-wrap" }}>
                {JSON.stringify(log.detail, null, 2)}
              </pre>
            ) : (
              "—"
            )}
          </Descriptions.Item>
        </Descriptions>
      )}
    </Drawer>
  );
}
