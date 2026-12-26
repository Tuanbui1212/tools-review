import {
  errorMessage,
  LoadError,
  shouldShowLoadError,
  UploadCloudIcon,
  useAuth,
} from "@crt/shared";
import {
  closestCenter,
  DndContext,
  DragEndEvent,
  KeyboardSensor,
  PointerSensor,
  useSensor,
  useSensors,
} from "@dnd-kit/core";
import {
  arrayMove,
  rectSortingStrategy,
  SortableContext,
  sortableKeyboardCoordinates,
} from "@dnd-kit/sortable";
import {
  Alert,
  App,
  Button,
  Card,
  Col,
  Input,
  message,
  Popconfirm,
  Row,
  Spin,
  Tag,
  Upload,
} from "antd";
import type { UploadFile } from "antd/es/upload/interface";
import { useEffect, useMemo, useRef, useState } from "react";
import { Navigate, useNavigate, useParams } from "react-router-dom";

import { useProject } from "../../projects/hooks/useProjects";
import { chapterApi, sortFilesByName } from "../api/chapterApi";
import { MaterialStageTag } from "../components/MaterialStageTag";
import { PageSelectGrid, SelectAllCheckbox } from "../components/PageSelectGrid";
import { SortablePageThumbnailCard } from "../components/SortablePageThumbnailCard";
import { UploadItemError, UploadProgress } from "../components/UploadProgress";
import { UploadStatusSummary, UploadStatusTag } from "../components/UploadStatusTag";
import {
  useChapter,
  useChapterPages,
  useClearAllPages,
  useRefreshChapter,
  useReorderPages,
} from "../hooks/useChapters";
import { useImageUpload } from "../hooks/useImageUpload";
import { useCreateMaterial, useMaterials } from "../hooks/useMaterials";
import { CHAPTER_STATUS_CONFIG, type ChapterPage } from "../types";

const { Dragger } = Upload;

// Mảng rỗng cố định: `?? []` tạo mảng mới mỗi lần render làm useEffect bên dưới chạy lặp vô hạn
const NO_PAGES: ChapterPage[] = [];

export function ChapterPagesPage() {
  const { projectId: pIdStr, chapterId: cIdStr } = useParams<{
    projectId: string;
    chapterId: string;
  }>();
  const navigate = useNavigate();
  const { user: actor } = useAuth();

  const projectId = Number(pIdStr);
  const chapterId = Number(cIdStr);

  const projectQuery = useProject(projectId);
  const chapterQuery = useChapter(chapterId);
  const pagesQuery = useChapterPages(chapterId);

  const project = projectQuery.data;
  const chapter = chapterQuery.data;
  const originalPages = pagesQuery.data ?? NO_PAGES;

  // State lưu thứ tự trang đang thao tác
  const [localPages, setLocalPages] = useState<ChapterPage[]>([]);
  const [hasOrderChanged, setHasOrderChanged] = useState(false);

  useEffect(() => {
    setLocalPages(originalPages);
    setHasOrderChanged(false);
  }, [originalPages]);

  const reorderMutation = useReorderPages(chapterId);
  const clearAllMutation = useClearAllPages(chapterId, projectId);
  const refreshChapter = useRefreshChapter(projectId);

  const upload = useImageUpload({
    open: (total) => chapterApi.startUpload(chapterId, total),
    onDone: (count) => {
      message.success(`Đã thêm ${count} ảnh vào chapter`);
      refreshChapter();
    },
  });

  // Mặc định chỉ xem, bấm "Sửa" mới hiện công cụ chỉnh sửa
  const [editMode, setEditMode] = useState(false);
  const { modal } = App.useApp();

  // Chọn ảnh để tạo tư liệu con (làm được ngay ở chế độ xem)
  const [picked, setPicked] = useState<Set<number>>(new Set());
  const [title, setTitle] = useState("");
  const materialsQuery = useMaterials(chapterId);
  const createMaterialMutation = useCreateMaterial(projectId, chapterId);
  const pickedIds = originalPages.filter((p) => picked.has(p.id)).map((p) => p.id);

  const handleCreateMaterial = async () => {
    try {
      const material = await createMaterialMutation.mutateAsync({
        page_ids: pickedIds,
        title: title.trim() || undefined,
      });
      message.success(`Đã tạo tư liệu con ${material.display_id}`);
      navigate(`/projects/${projectId}/materials/${material.id}`);
    } catch (err) {
      message.error(errorMessage(err));
    }
  };

  const hasPermission = useMemo(() => {
    if (!actor || !project) return false;
    return (
      actor.system_role === "admin" ||
      actor.system_role === "root" ||
      project.my_role === "owner" ||
      project.my_role === "member"
    );
  }, [actor, project]);
  const canEdit = hasPermission && editMode;

  const leaveEditMode = () => {
    const exit = () => {
      setEditMode(false);
    };
    if (!hasOrderChanged) {
      exit();
      return;
    }
    modal.confirm({
      title: "Bỏ thay đổi chưa lưu?",
      content: "Bạn có thay đổi chưa lưu. Thoát chế độ sửa thì các thay đổi này sẽ mất.",
      okText: "Bỏ thay đổi",
      cancelText: "Sửa tiếp",
      okButtonProps: { danger: true },
      onOk: () => {
        setLocalPages(originalPages);
        setHasOrderChanged(false);
        exit();
      },
    });
  };

  // Cấu hình cảm biến DND
  const sensors = useSensors(
    useSensor(PointerSensor, {
      activationConstraint: {
        distance: 5,
      },
    }),
    useSensor(KeyboardSensor, {
      coordinateGetter: sortableKeyboardCoordinates,
    })
  );

  const handleDragEnd = (event: DragEndEvent) => {
    const { active, over } = event;
    if (!over || active.id === over.id) return;

    setLocalPages((prev) => {
      const oldIndex = prev.findIndex((p) => p.id === active.id);
      const newIndex = prev.findIndex((p) => p.id === over.id);
      if (oldIndex === -1 || newIndex === -1) return prev;

      const reordered = arrayMove(prev, oldIndex, newIndex);
      return reordered.map((p, idx) => ({ ...p, page_number: idx + 1 }));
    });
    setHasOrderChanged(true);
  };

  const handleSaveOrder = async () => {
    try {
      const pageIds = localPages.map((p) => p.id);
      await reorderMutation.mutateAsync(pageIds);
      message.success("Đã lưu thứ tự trang mới thành công");
      setHasOrderChanged(false);
    } catch (err) {
      message.error(errorMessage(err));
    }
  };

  const handleClearAll = async () => {
    try {
      await clearAllMutation.mutateAsync();
      message.success("Đã xoá toàn bộ trang ảnh của tập truyện");
    } catch (err) {
      message.error(errorMessage(err));
    }
  };

  const batchFilesRef = useRef<File[]>([]);
  const batchTimerRef = useRef<NodeJS.Timeout | null>(null);

  const processBatchUpload = () => {
    const files = sortFilesByName(batchFilesRef.current);
    batchFilesRef.current = [];
    if (!files.length) return;
    // Lần trước đã xong: bỏ danh sách cũ. Đang tải dở thì ảnh mới nối vào sau.
    if (upload.phaseRef.current === "idle") upload.clear();
    upload.add(files);
    void upload.run();
  };

  const handleCancelUpload = async () => {
    try {
      await upload.cancel();
      message.info("Đã huỷ tải ảnh");
    } catch (err) {
      message.error(errorMessage(err));
    }
    upload.clear();
  };

  const handleFileIncoming = (file: UploadFile) => {
    const raw: unknown = (file as unknown as { originFileObj?: File })?.originFileObj ?? file;
    if (raw && (raw instanceof File || raw instanceof Blob)) {
      batchFilesRef.current.push(raw as File);
    }

    if (batchTimerRef.current) {
      clearTimeout(batchTimerRef.current);
    }
    batchTimerRef.current = setTimeout(() => {
      processBatchUpload();
    }, 100);

    return false;
  };

  if (projectQuery.isLoading || chapterQuery.isLoading) {
    return (
      <div style={{ textAlign: "center", padding: "80px 0" }}>
        <Spin size="large" tip="Đang tải dữ liệu chapter..." />
      </div>
    );
  }

  const loadError = projectQuery.error ?? chapterQuery.error;
  if (shouldShowLoadError(loadError, Boolean(project && chapter)) || !project || !chapter) {
    return (
      <LoadError
        error={loadError}
        notFoundTitle="Không mở được tập truyện"
        backLabel="Quay lại dự án"
        onBack={() => navigate(`/projects/${projectId}`)}
        onRetry={() => {
          void projectQuery.refetch();
          void chapterQuery.refetch();
        }}
      />
    );
  }

  if (chapter.parent_id !== null) {
    return <Navigate to={`/projects/${projectId}/materials/${chapter.id}`} replace />;
  }

  const statusConf = CHAPTER_STATUS_CONFIG[chapter.status] || {
    label: chapter.status,
    color: "default",
  };

  return (
    <div style={{ paddingBottom: 40 }}>
      {/* Header chính */}
      <div
        style={{
          display: "flex",
          justifyContent: "space-between",
          alignItems: "center",
          flexWrap: "wrap",
          gap: 16,
          marginBottom: 24,
          paddingBottom: 16,
          borderBottom: "1px solid var(--crt-border)",
        }}
      >
        <div style={{ display: "flex", alignItems: "center", gap: 12 }}>
          <Button
            onClick={() => navigate(`/projects/${projectId}`)}
            style={{
              display: "inline-flex",
              alignItems: "center",
              gap: 6,
              background: "rgba(var(--crt-tint), 0.05)",
              border: "1px solid var(--crt-border)",
            }}
          >
            ← Quay lại
          </Button>

          <h1 style={{ margin: 0, fontSize: 20, fontWeight: 700, color: "var(--crt-text)" }}>
            {chapter.display_id} · Chapter {chapter.chapter_number}
            {chapter.title ? `: ${chapter.title}` : ""}
          </h1>
          <Tag color={statusConf.color}>{statusConf.label}</Tag>
          <Tag>{localPages.length} trang</Tag>
        </div>

        {hasPermission && !editMode && (
          <Button type="primary" onClick={() => setEditMode(true)}>
            Sửa
          </Button>
        )}

        {canEdit && (
          <div style={{ display: "flex", gap: 10, flexWrap: "wrap" }}>
            <Button onClick={leaveEditMode}>Xong</Button>

            {hasOrderChanged && (
              <Button
                type="primary"
                onClick={handleSaveOrder}
                loading={reorderMutation.isPending}
                style={{ background: "var(--crt-green)", borderColor: "var(--crt-green)", fontWeight: 600 }}
              >
                Lưu thứ tự mới
              </Button>
            )}

            {chapter.total_pages > 0 && (
              <Popconfirm
                title="Xoá tất cả ảnh của chapter này?"
                description="Toàn bộ file ảnh sẽ bị xoá khỏi máy chủ."
                okText="Xoá tất cả"
                cancelText="Huỷ"
                okButtonProps={{ danger: true }}
                onConfirm={handleClearAll}
              >
                <Button danger loading={clearAllMutation.isPending}>
                  Xoá tất cả ảnh
                </Button>
              </Popconfirm>
            )}
          </div>
        )}
      </div>

      <UploadProgress upload={upload} onCancel={() => void handleCancelUpload()} />

      {upload.items.length > 0 && (
        <Card
          size="small"
          style={{ marginBottom: 20 }}
          title={<UploadStatusSummary statuses={upload.items.map((u) => u.status)} />}
          extra={
            upload.phase === "idle" && (
              <Button size="small" onClick={upload.clear}>
                Đóng
              </Button>
            )
          }
        >
          <div
            style={{
              display: "grid",
              gridTemplateColumns: "repeat(auto-fill, minmax(130px, 1fr))",
              gap: 12,
              maxHeight: 360,
              overflowY: "auto",
            }}
          >
            {upload.items.map((u) => (
              <Card key={u.id} size="small" bodyStyle={{ padding: 8 }}>
                <img
                  src={u.url}
                  alt={u.file.name}
                  style={{ width: "100%", height: 130, objectFit: "contain", background: "var(--crt-image-bg)" }}
                />
                <div
                  title={u.file.name}
                  style={{
                    fontSize: 12,
                    margin: "4px 0",
                    whiteSpace: "nowrap",
                    overflow: "hidden",
                    textOverflow: "ellipsis",
                  }}
                >
                  {u.file.name}
                </div>
                <UploadStatusTag status={u.status} />
                <UploadItemError item={u} upload={upload} />
              </Card>
            ))}
          </div>
        </Card>
      )}

      {(materialsQuery.data?.length ?? 0) > 0 && (
        <Card size="small" title="Tư liệu con" style={{ marginBottom: 20 }}>
          <div style={{ display: "flex", gap: 10, flexWrap: "wrap" }}>
            {materialsQuery.data?.map((m) => (
              <Button
                key={m.id}
                onClick={() => navigate(`/projects/${projectId}/materials/${m.id}`)}
              >
                {m.display_id}
                {m.title ? ` · ${m.title}` : ""} · {m.total_pages} ảnh{" "}
                <MaterialStageTag stage={m.stage} />
              </Button>
            ))}
          </div>
        </Card>
      )}

              <Row gutter={[24, 24]}>
                {/* Cột trái: tải thêm ảnh, chỉ hiện khi đang sửa */}
                {canEdit && (
                  <Col xs={24} md={10} lg={8} xl={7} xxl={5}>
                    <Card
                      bordered
                      style={{
                        background: "var(--crt-surface)",
                        borderColor: "var(--crt-border)",
                        borderRadius: 12,
                      }}
                      bodyStyle={{ padding: 20 }}
                    >
                      {/* Vùng upload thêm ảnh */}
                      <div>
                          <label
                            style={{
                              display: "block",
                              fontSize: 13,
                              fontWeight: 600,
                              marginBottom: 6,
                              color: "var(--crt-text)",
                            }}
                          >
                            Thêm ảnh trang chapter
                          </label>
                          <Dragger
                            multiple
                            accept="image/png,image/jpeg,image/jpg,image/webp,.png,.jpg,.jpeg,.webp"
                            disabled={upload.phase === "finishing"}
                            beforeUpload={handleFileIncoming}
                            showUploadList={false}
                            style={{
                              padding: "20px 12px",
                              background: "rgba(var(--crt-tint), 0.02)",
                              border: "1.5px dashed rgba(var(--crt-tint), 0.2)",
                              borderRadius: 10,
                              cursor: "pointer",
                            }}
                          >
                            <p style={{ margin: "0 auto 8px", color: "var(--crt-text-muted)" }}>
                              <UploadCloudIcon size={34} />
                            </p>
                            <p style={{ fontSize: 13, fontWeight: 600, margin: "0 0 4px", color: "var(--crt-text)" }}>
                              Click hoặc kéo thả ảnh vào đây
                            </p>
                            <p style={{ fontSize: 12, color: "var(--crt-text-muted)", margin: 0 }}>
                              Hỗ trợ nhiều ảnh • Tải lên ngay
                            </p>
                          </Dragger>
                      </div>
                    </Card>
                  </Col>
                )}

                {/* Cột phải: Sắp xếp thứ tự trang (kéo thả) */}
                <Col {...(canEdit ? { xs: 24, md: 14, lg: 16, xl: 17, xxl: 19 } : { span: 24 })}>
                  <Card
                    bordered
                    title={
                      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 8 }}>
                        {canEdit || !hasPermission ? (
                          <span style={{ fontSize: 16, fontWeight: 600 }}>
                            {canEdit ? "Sắp xếp thứ tự trang (kéo thả)" : "Danh sách trang"}
                          </span>
                        ) : (
                          <SelectAllCheckbox
                            pages={originalPages}
                            selected={picked}
                            onChange={setPicked}
                          />
                        )}
                        <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
                          {hasPermission && !canEdit && originalPages.length > 0 && (
                            <>
                              <Input
                                value={title}
                                onChange={(e) => setTitle(e.target.value)}
                                placeholder={chapter.title || `Chapter ${chapter.chapter_number}`}
                                title="Để trống thì lấy theo tên của chapter này"
                                aria-label="Tên tư liệu con"
                                maxLength={255}
                                style={{ width: 200 }}
                              />
                              <Button
                                type="primary"
                                disabled={pickedIds.length === 0}
                                loading={createMaterialMutation.isPending}
                                onClick={() => void handleCreateMaterial()}
                              >
                                Tạo tư liệu con ({pickedIds.length} ảnh)
                              </Button>
                            </>
                          )}
                          {hasOrderChanged && (
                            <Tag color="warning" style={{ margin: 0 }}>
                              Chưa lưu thứ tự
                            </Tag>
                          )}
                          {canEdit && hasOrderChanged && (
                            <Button
                              size="small"
                              type="primary"
                              onClick={handleSaveOrder}
                              loading={reorderMutation.isPending}
                              style={{ background: "var(--crt-green)", borderColor: "var(--crt-green)" }}
                            >
                              Lưu thứ tự
                            </Button>
                          )}
                        </div>
                      </div>
                    }
                    style={{
                      background: "var(--crt-surface)",
                      borderColor: "var(--crt-border)",
                      borderRadius: 12,
                      minHeight: 520,
                    }}
                    bodyStyle={{ padding: 20 }}
                  >
                    {pagesQuery.isLoading ? (
                      <div style={{ textAlign: "center", padding: "60px 0" }}>
                        <Spin tip="Đang tải danh sách trang..." />
                      </div>
                    ) : pagesQuery.isError && !pagesQuery.data ? (
                      <Alert
                        type="error"
                        showIcon
                        message={errorMessage(pagesQuery.error)}
                        action={<Button onClick={() => void pagesQuery.refetch()}>Thử lại</Button>}
                      />
                    ) : localPages.length === 0 ? (
                      <div
                        style={{
                          textAlign: "center",
                          padding: "100px 20px",
                          color: "var(--crt-text-muted)",
                        }}
                      >
                        <div style={{ opacity: 0.3, marginBottom: 12 }}>
                          <UploadCloudIcon size={64} />
                        </div>
                        <div style={{ fontSize: 16, fontWeight: 500 }}>
                          Chưa có ảnh nào được thêm
                        </div>
                        <div style={{ fontSize: 13, marginTop: 6, opacity: 0.7 }}>
                          {canEdit ? "Kéo thả ảnh vào vùng bên trái để bắt đầu" : ""}
                        </div>
                      </div>
                    ) : hasPermission && !canEdit ? (
                      <PageSelectGrid
                        pages={originalPages}
                        selected={picked}
                        onChange={setPicked}
                        disabled={createMaterialMutation.isPending}
                      />
                    ) : (
                      <DndContext
                        sensors={sensors}
                        collisionDetection={closestCenter}
                        onDragEnd={handleDragEnd}
                      >
                        <SortableContext
                          items={localPages.map((p) => p.id)}
                          strategy={rectSortingStrategy}
                        >
                          <div
                            style={{
                              display: "grid",
                              gridTemplateColumns: "repeat(auto-fill, minmax(170px, 1fr))",
                              gap: 16,
                            }}
                          >
                            {localPages.map((page) => (
                              <SortablePageThumbnailCard
                                key={page.id}
                                page={page}
                                chapterId={chapterId}
                                projectId={projectId}
                                canEdit={canEdit}
                              />
                            ))}
                          </div>
                        </SortableContext>
                      </DndContext>
                    )}
                  </Card>
                </Col>
              </Row>
    </div>
  );
}
