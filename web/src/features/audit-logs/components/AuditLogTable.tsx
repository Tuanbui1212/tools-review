import { Table } from "antd";
import type { ColumnsType, TablePaginationConfig } from "antd/es/table";

import { formatTime } from "../lib/labels";
import type { AuditLog } from "../types";
import { AuditActor } from "./AuditActor";
import { AuditResultTag } from "./AuditResultTag";

interface AuditLogTableProps {
  logs: AuditLog[];
  loading: boolean;
  /** Số thứ tự của dòng đầu trang (đánh liên tục qua các trang). */
  firstIndex: number;
  emptyText: string;
  pagination: TablePaginationConfig;
  onOpen(log: AuditLog): void;
}

export function AuditLogTable({
  logs,
  loading,
  firstIndex,
  emptyText,
  pagination,
  onOpen,
}: AuditLogTableProps) {
  const columns: ColumnsType<AuditLog> = [
    {
      title: "STT",
      key: "stt",
      width: 72,
      align: "center",
      render: (_, __, index) => <span className="crt-muted">{firstIndex + index}</span>,
    },
    {
      title: "Thời gian",
      dataIndex: "created_at",
      width: 108,
      render: (value: string) => formatTime(value),
    },
    {
      title: "Tài khoản",
      key: "actor",
      width: 148,
      render: (_, log) => <AuditActor log={log} />,
    },
    {
      title: "Hành động",
      key: "action",
      width: 150,
      render: (_, log) => (
        <>
          <div style={{ fontWeight: 600 }}>{log.action_label}</div>
          <div className="crt-muted" style={{ fontSize: 12 }}>
            {log.category_label}
          </div>
        </>
      ),
    },
    {
      title: "Nội dung",
      dataIndex: "message",
      render: (value: string) => <span style={{ overflowWrap: "anywhere" }}>{value}</span>,
    },
    {
      title: "Dự án",
      dataIndex: "project_name",
      width: 130,
      ellipsis: true,
      render: (value: string | null) => value ?? <span className="crt-muted">—</span>,
    },
    {
      title: "Kết quả",
      key: "result",
      width: 134,
      render: (_, log) => <AuditResultTag log={log} />,
    },
  ];

  return (
    <Table<AuditLog>
      className="crt-table"
      rowKey="id"
      size="middle"
      tableLayout="fixed"
      columns={columns}
      dataSource={logs}
      loading={loading}
      pagination={pagination}
      scroll={{ x: 940 }}
      locale={{ emptyText }}
      onRow={(log) => ({
        onClick: () => onOpen(log),
        onKeyDown: (event) => {
          if (event.key === "Enter") onOpen(log);
        },
        tabIndex: 0,
        style: { cursor: "pointer" },
      })}
    />
  );
}
