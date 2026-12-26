import { errorMessage } from "@crt/shared";
import {
  Alert,
  Button,
  Card,
  Empty,
  Select,
  Space,
  Table,
  Tag,
} from "antd";
import type { ColumnsType } from "antd/es/table";
import { useEffect, useMemo, useState } from "react";
import { Link, useNavigate } from "react-router-dom";

import { useChapters } from "../hooks/useChapters";
import { useConfirmDelete } from "../hooks/useMaterials";
import {
  CHAPTER_STATUS_CONFIG,
  type Chapter,
  type ChapterListItem,
  type ChapterStatus,
  type Material,
  type MaterialStage,
} from "../types";
import { CreateChapterModal } from "./CreateChapterModal";
import { MaterialStageTag } from "./MaterialStageTag";

interface ChapterListTabProps {
  projectId: number;
  canEdit: boolean;
  canManage: boolean;
}

export function ChapterListTab({ projectId, canEdit, canManage }: ChapterListTabProps) {
  const navigate = useNavigate();
  const PAGE_SIZE = 24;
  const [currentPage, setCurrentPage] = useState<number>(1);
  const [statusFilter, setStatusFilter] = useState<string>("all");
  const [modalOpen, setModalOpen] = useState(false);
  const [editingChapter, setEditingChapter] = useState<Chapter | null>(null);

  const { data, isLoading, isError, error, refetch, isPlaceholderData } = useChapters(projectId, {
    page: currentPage,
    page_size: PAGE_SIZE,
    status: statusFilter === "all" ? undefined : statusFilter,
  });

  const chapters = data?.items ?? [];
  const total = data?.total ?? 0;

  // Tự động lùi trang nếu số trang tối đa giảm xuống (ví dụ xóa hết chapter ở trang 3 thì lùi về trang 2)
  useEffect(() => {
    if (!data || isPlaceholderData) return; // đang tải / lỗi: giữ nguyên trang đang xem
    const maxPage = Math.max(1, Math.ceil(data.total / PAGE_SIZE));
    if (currentPage > maxPage) {
      setCurrentPage(maxPage);
    }
  }, [data, isPlaceholderData, currentPage]);

  const nextChapterNumber = useMemo(() => {
    if (!chapters.length) return 1;
    const maxNum = Math.max(...chapters.map((c) => c.chapter_number));
    return maxNum + 1;
  }, [chapters]);

  const { deleteMaterial, deleteParent } = useConfirmDelete(projectId);

  // Mặc định mở hết: chỉ nhớ những tư liệu cha người dùng đã tự đóng
  const [collapsed, setCollapsed] = useState<ReadonlySet<number>>(new Set());
  const setExpanded = (chapterId: number, expanded: boolean) =>
    setCollapsed((prev) => {
      const next = new Set(prev);
      if (expanded) next.delete(chapterId);
      else next.add(chapterId);
      return next;
    });

  const materialColumns: ColumnsType<Material> = [
    {
      title: "Mã",
      dataIndex: "display_id",
      width: 120,
      render: (id: string, record) => (
        <Link to={`/projects/${projectId}/materials/${record.id}`}>
          <Tag color="geekblue" style={{ cursor: "pointer" }}>
            {id}
          </Tag>
        </Link>
      ),
    },
    { title: "Tên", dataIndex: "title", render: (title: string | null) => title || "—" },
    { title: "Số ảnh", dataIndex: "total_pages", width: 90 },
    { title: "Số khung", dataIndex: "panel_count", width: 100 },
    { title: "Câu thoại", dataIndex: "dialogue_count", width: 100 },
    {
      title: "Trạng thái",
      dataIndex: "stage",
      width: 160,
      render: (stage: MaterialStage) => <MaterialStageTag stage={stage} />,
    },
    {
      title: "Người tạo",
      dataIndex: "created_by_name",
      width: 130,
      render: (name: string | null) => name || "—",
    },
    {
      title: "Ngày tạo",
      dataIndex: "created_at",
      width: 120,
      render: (value: string) => new Date(value).toLocaleDateString("vi-VN"),
    },
    {
      title: "Thao tác",
      key: "actions",
      width: 90,
      render: (_, record) => (
        <Space size={8} onClick={(e) => e.stopPropagation()}>
          {canManage && (
            <Button size="small" danger onClick={() => deleteMaterial(record)}>
              Xoá
            </Button>
          )}
        </Space>
      ),
    },
  ];

  const columns: ColumnsType<ChapterListItem> = [
    {
      title: "Mã",
      dataIndex: "display_id",
      key: "display_id",
      width: 80,
      render: (id: string) => (
        <Tag color="volcano" style={{ fontWeight: 600, fontSize: 13, padding: "2px 8px" }}>
          {id}
        </Tag>
      ),
    },
    {
      title: "Tiêu đề",
      dataIndex: "title",
      key: "title",
      render: (title: string | null, record) => (
        <Link
          to={`/projects/${projectId}/chapters/${record.id}`}
          onClick={(e) => e.stopPropagation()}
          style={{ display: "inline-flex", flexDirection: "column", gap: 2, color: "inherit" }}
        >
          <span style={{ fontWeight: 500, fontSize: 14 }}>
            Chapter {record.chapter_number}
            {title && title.trim() !== `Chapter ${record.chapter_number}` ? `: ${title}` : ""}
          </span>
          <span style={{ fontSize: 12, color: "var(--crt-text-muted)" }}>
            Tạo ngày: {new Date(record.created_at).toLocaleDateString("vi-VN")}
          </span>
        </Link>
      ),
    },
    {
      title: "Số trang ảnh",
      dataIndex: "total_pages",
      key: "total_pages",
      width: 140,
      render: (count: number) => (
        <span style={{ fontWeight: 500 }}>
          {count > 0 ? (
            <Tag color="cyan">{count} trang</Tag>
          ) : (
            <Tag color="default">0 trang</Tag>
          )}
        </span>
      ),
    },
    {
      title: "Tư liệu con",
      dataIndex: "materials",
      key: "materials",
      width: 110,
      render: (materials: Material[]) => materials.length,
    },
    {
      title: "Trạng thái",
      dataIndex: "status",
      key: "status",
      width: 180,
      render: (status: ChapterStatus) => {
        const conf = CHAPTER_STATUS_CONFIG[status] || { label: status, color: "default" };
        return <Tag color={conf.color}>{conf.label}</Tag>;
      },
    },
    {
      title: "Thao tác",
      key: "actions",
      width: 140,
      render: (_, record) => (
        <Space size={8} onClick={(e) => e.stopPropagation()}>
          {canEdit && (
            <Button
              size="small"
              onClick={() => {
                setEditingChapter(record);
                setModalOpen(true);
              }}
            >
              Sửa
            </Button>
          )}

          {canManage && (
            <Button size="small" danger onClick={() => deleteParent(record, record.materials)}>
              Xoá
            </Button>
          )}
        </Space>
      ),
    },
  ];

  return (
    <Card style={{ marginTop: 16 }}>
      <div
        style={{
          display: "flex",
          justifyContent: "space-between",
          alignItems: "center",
          marginBottom: 16,
          flexWrap: "wrap",
          gap: 12,
        }}
      >
        <Space size={12}>
          <span style={{ fontWeight: 500 }}>Lọc trạng thái:</span>
          <Select
            style={{ width: 195 }}
            value={statusFilter}
            onChange={(val) => {
              setStatusFilter(val ?? "all");
              setCurrentPage(1);
            }}
            allowClear
            options={[
              { value: "all", label: "Tất cả trạng thái" },
              { value: "draft", label: "Chưa có ảnh" },
              { value: "ready", label: "Đã có ảnh" },
            ]}
          />
        </Space>

        {canEdit && (
          <Button
            type="primary"
            style={{ background: "var(--crt-green)", borderColor: "var(--crt-green)", fontWeight: 600 }}
            onClick={() => navigate(`/projects/${projectId}/chapters/create`)}
          >
            + Thêm Chapter mới
          </Button>
        )}
      </div>

      {isError && (
        <Alert
          type="error"
          showIcon
          message={errorMessage(error)}
          action={<Button onClick={() => void refetch()}>Thử lại</Button>}
          style={{ marginBottom: 16 }}
        />
      )}
      <Table
        rowKey="id"
        columns={columns}
        dataSource={chapters}
        loading={isLoading}
        onRow={(c) =>
          c.materials.length > 0
            ? {
                onClick: () => setExpanded(c.id, collapsed.has(c.id)),
                style: { cursor: "pointer" },
              }
            : {}
        }
        expandable={{
          expandedRowKeys: chapters
            .filter((c) => c.materials.length > 0 && !collapsed.has(c.id))
            .map((c) => c.id),
          rowExpandable: (c) => c.materials.length > 0,
          expandIcon: ({ expanded, expandable, record }) =>
            expandable && (
              <button
                type="button"
                aria-expanded={expanded}
                aria-label={`${expanded ? "Đóng" : "Mở"} danh sách tư liệu con của ${record.display_id}`}
                onClick={(e) => {
                  e.stopPropagation();
                  setExpanded(record.id, !expanded);
                }}
                style={{
                  background: "none",
                  border: 0,
                  padding: 6,
                  cursor: "pointer",
                  color: "var(--crt-text)",
                  lineHeight: 1,
                  transform: expanded ? "rotate(90deg)" : undefined,
                  transition: "transform 0.15s",
                }}
              >
                ▶
              </button>
            ),
          expandedRowRender: (c) => (
            <Table
              rowKey="id"
              size="small"
              columns={materialColumns}
              dataSource={c.materials}
              pagination={false}
              onRow={(m) => ({
                onClick: (e) => {
                  // Bấm vào mã (link) thì link tự chuyển trang
                  if (!(e.target as HTMLElement).closest("a"))
                    navigate(`/projects/${projectId}/materials/${m.id}`);
                },
                style: { cursor: "pointer" },
              })}
            />
          ),
        }}
        pagination={
          total > PAGE_SIZE
            ? {
                current: currentPage,
                pageSize: PAGE_SIZE,
                total,
                onChange: (page) => setCurrentPage(page),
                showTotal: (total) => `Tổng ${total} tập truyện`,
                hideOnSinglePage: true,
                showSizeChanger: false,
              }
            : false
        }
        locale={{
          emptyText: (
            <Empty
              description={
                isError
                  ? "Không tải được danh sách tập truyện"
                  : statusFilter === "all"
                    ? "Chưa có tập truyện nào trong dự án này"
                    : "Không có tập truyện nào ở trạng thái này"
              }
              image={Empty.PRESENTED_IMAGE_SIMPLE}
            >
              {canEdit && !isError && statusFilter === "all" && (
                <Button
                  type="primary"
                  style={{ background: "var(--crt-green)", borderColor: "var(--crt-green)", fontWeight: 600 }}
                  onClick={() => navigate(`/projects/${projectId}/chapters/create`)}
                >
                  Tạo tập truyện đầu tiên
                </Button>
              )}
            </Empty>
          ),
        }}
      />

      <CreateChapterModal
        projectId={projectId}
        open={modalOpen}
        onClose={() => {
          setModalOpen(false);
          setEditingChapter(null);
        }}
        chapterToEdit={editingChapter}
        nextChapterNumber={nextChapterNumber}
      />
    </Card>
  );
}
