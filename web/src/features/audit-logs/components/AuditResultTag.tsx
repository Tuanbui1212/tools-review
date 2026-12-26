import { Tag } from "antd";

import { RESULTS } from "../lib/labels";
import type { AuditLog } from "../types";

/** Kết quả; thất bại thì kèm mã HTTP và mã lỗi. */
export function AuditResultTag({ log }: { log: AuditLog }) {
  const result = RESULTS[log.result] ?? { label: log.result, color: "default" };
  const codes =
    log.result === "success"
      ? ""
      : [log.status_code, log.error_code].filter((code) => code !== null).join(" · ");
  return (
    <div>
      <Tag color={result.color} style={{ margin: 0 }}>
        {result.label}
      </Tag>
      {codes && (
        <div className="crt-muted" style={{ fontSize: 12, marginTop: 4, overflowWrap: "anywhere" }}>
          {codes}
        </div>
      )}
    </div>
  );
}
