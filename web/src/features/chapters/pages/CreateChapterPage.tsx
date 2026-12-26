import {
  errorMessage,
  LoadError,
  shouldShowLoadError,
  UploadCloudIcon,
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
  Button,
  Card,
  Col,
  Input,
  InputNumber,
  message,
  Row,
  Spin,
  Upload,
} from "antd";
import type { UploadFile } from "antd/es/upload/interface";
import { useEffect, useRef, useState } from "react";
import { useNavigate, useParams } from "react-router-dom";

import { useProject } from "../../projects/hooks/useProjects";
import { SortablePreviewImageCard } from "../components/SortablePreviewImageCard";
import {
  useCreateChapter,
  useNextChapterNumber,
  useRefreshChapter,
} from "../hooks/useChapters";
import { useImageUpload } from "../hooks/useImageUpload";
import { chapterApi, sortFilesByName } from "../api/chapterApi";
import { UploadProgress } from "../components/UploadProgress";
import { UploadStatusSummary } from "../components/UploadStatusTag";

const { Dragger } = Upload;

export function CreateChapterPage() {
  const { projectId: pIdStr } = useParams<{ projectId: string }>();
  const navigate = useNavigate();
  const projectId = Number(pIdStr);

  const projectQuery = useProject(projectId);
  const nextNumberQuery = useNextChapterNumber(projectId);

  const [chapterNumber, setChapterNumber] = useState<number | null>(null);
  const [title, setTitle] = useState("");
  const [creatingEmpty, setCreatingEmpty] = useState(false);
  const refreshChapter = useRefreshChapter(projectId);

  // Chapter được tạo cùng lần tải ảnh: huỷ hoặc rời trang thì Main bỏ luôn chapter (D089)
  const upload = useImageUpload({
    open: (total) =>
      chapterApi.startChapterUpload(
        projectId,
        { chapter_number: chapterNumber ?? 0, title: title.trim() || null },
        total,
      ),
    idleWhenOpenFails: true,
    onDone: (count) => {
      message.success(`Đã tạo Chapter ${chapterNumber} với ${count} trang`);
      refreshChapter();
      navigate(`/projects/${projectId}`);
    },
  });
  const images = upload.items;
  const started = upload.phase !== "idle";
  const isSaving = started || creatingEmpty;

  // Chưa mở được lần tải (trùng số chapter, mất mạng...): báo lỗi, sửa rồi bấm Lưu lại
  useEffect(() => {
    if (upload.phase === "idle" && upload.failure) message.error(upload.failure);
  }, [upload.phase, upload.failure]);

  const createChapterMutation = useCreateChapter(projectId);

  // Điền sẵn số chapter tiếp theo 1 lần, khi đã có danh sách từ Main (chưa tải xong mà điền thì
  // luôn ra số 1 và bị báo trùng)
  const nextChapterNumber = nextNumberQuery.data;
  const numberFilledRef = useRef(false);
  useEffect(() => {
    if (numberFilledRef.current || nextChapterNumber === undefined) return;
    numberFilledRef.current = true;
    setChapterNumber((prev) => prev ?? nextChapterNumber);
  }, [nextChapterNumber]);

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

    upload.setItems((prev) => {
      const oldIndex = prev.findIndex((item) => item.id === active.id);
      const newIndex = prev.findIndex((item) => item.id === over.id);
      if (oldIndex === -1 || newIndex === -1) return prev;
      return arrayMove(prev, oldIndex, newIndex);
    });
  };

  const batchFilesRef = useRef<File[]>([]);
  const batchTimerRef = useRef<NodeJS.Timeout | null>(null);

  const processBatchFiles = () => {
    const files = [...batchFilesRef.current];
    batchFilesRef.current = [];
    if (!files.length) return;

    upload.add(sortFilesByName(files));
    message.success(`Đã thêm ${files.length} ảnh vào danh sách xem trước`);
  };

  const handleBeforeUpload = (file: UploadFile) => {
    const raw: unknown = (file as unknown as { originFileObj?: File })?.originFileObj ?? file;
    if (raw && (raw instanceof File || raw instanceof Blob)) {
      batchFilesRef.current.push(raw as File);
    }

    if (batchTimerRef.current) {
      clearTimeout(batchTimerRef.current);
    }
    batchTimerRef.current = setTimeout(() => {
      processBatchFiles();
    }, 100);

    return false;
  };

  const handleCancel = async () => {
    try {
      await upload.cancel();
      message.info("Đã huỷ, chapter chưa được tạo");
    } catch (err) {
      message.error(errorMessage(err));
    }
    refreshChapter();
  };

  const handleSave = async () => {
    if (!chapterNumber || chapterNumber < 1) {
      message.error("Vui lòng nhập số thứ tự chapter (>= 1)");
      return;
    }
    if (images.length > 0) {
      void upload.run();
      return;
    }
    setCreatingEmpty(true);
    try {
      await createChapterMutation.mutateAsync({
        chapter_number: chapterNumber,
        title: title.trim() || null,
      });
      message.success(`Đã tạo Chapter ${chapterNumber}, chưa có ảnh`);
      navigate(`/projects/${projectId}`);
    } catch (err) {
      message.error(errorMessage(err));
      setCreatingEmpty(false);
    }
  };

  if (projectQuery.isLoading) {
    return (
      <div style={{ textAlign: "center", padding: "80px 0" }}>
        <Spin size="large" tip="Đang tải dữ liệu dự án..." />
      </div>
    );
  }

  if (shouldShowLoadError(projectQuery.error, Boolean(projectQuery.data))) {
    return (
      <LoadError
        error={projectQuery.error}
        notFoundTitle="Không mở được dự án"
        backLabel="Quay lại danh sách dự án"
        onBack={() => navigate("/projects")}
        onRetry={() => void projectQuery.refetch()}
      />
    );
  }

  return (
    <div style={{ paddingBottom: 40 }}>
      {/* Thanh tiêu đề Header */}
      <div
        style={{
          display: "flex",
          justifyContent: "space-between",
          alignItems: "center",
          marginBottom: 24,
          paddingBottom: 16,
          borderBottom: "1px solid var(--crt-border)",
        }}
      >
        <Button
          onClick={() => navigate(`/projects/${projectId}`)}
          disabled={creatingEmpty}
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

        <h1
          style={{
            margin: 0,
            fontSize: 22,
            fontWeight: 700,
            color: "var(--crt-text)",
            textAlign: "center",
          }}
        >
          Thêm chapter mới
        </h1>

        <div style={{ display: "flex", gap: 10, alignItems: "center" }}>
          <Button
            type="primary"
            onClick={handleSave}
            loading={creatingEmpty || upload.phase === "running" || upload.phase === "finishing"}
            disabled={isSaving}
            style={{
              background: "var(--crt-green)",
              borderColor: "var(--crt-green)",
              fontWeight: 600,
              height: 38,
              padding: "0 22px",
            }}
          >
            {isSaving && upload.phase !== "paused" ? "Đang lưu..." : "Lưu chapter"}
          </Button>
        </div>
      </div>

      <UploadProgress upload={upload} onCancel={() => void handleCancel()} />

      {/* Bố cục 2 cột */}
      <Row gutter={[24, 24]}>
        {/* Cột trái: Form thông tin & Upload (gọn gàng) */}
        <Col xs={24} md={10} lg={8} xl={7} xxl={5}>
          <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
            <Card
              bordered
              style={{
                background: "var(--crt-surface)",
                borderColor: "var(--crt-border)",
                borderRadius: 12,
              }}
              bodyStyle={{ padding: 20 }}
            >
              {/* Số chapter */}
              <div style={{ marginBottom: 18 }}>
                <label
                  style={{
                    display: "block",
                    fontSize: 14,
                    fontWeight: 600,
                    marginBottom: 8,
                    color: "var(--crt-text)",
                  }}
                >
                  Số chapter{" "}
                  <span style={{ color: "var(--crt-green)", fontWeight: 500, fontSize: 13 }}>
                    (tự động tăng)
                  </span>
                </label>
                <InputNumber
                  min={1}
                  precision={0}
                  disabled={isSaving}
                  value={chapterNumber}
                  onChange={(val) => setChapterNumber(val)}
                  style={{
                    width: "100%",
                    height: 42,
                    fontSize: 16,
                    fontWeight: 600,
                    borderRadius: 8,
                  }}
                  placeholder="1"
                />
              </div>

              {/* Tiêu đề chapter */}
              <div style={{ marginBottom: 18 }}>
                <label
                  style={{
                    display: "block",
                    fontSize: 14,
                    fontWeight: 600,
                    marginBottom: 8,
                    color: "var(--crt-text)",
                  }}
                >
                  Tiêu đề chapter
                </label>
                <Input
                  value={title}
                  disabled={isSaving}
                  onChange={(e) => setTitle(e.target.value)}
                  placeholder="Hãy nhập nội dung"
                  style={{ height: 42, borderRadius: 8, fontSize: 14 }}
                />
              </div>

              {/* Vùng tải ảnh */}
              <div>
                <label
                  style={{
                    display: "block",
                    fontSize: 14,
                    fontWeight: 600,
                    marginBottom: 8,
                    color: "var(--crt-text)",
                  }}
                >
                  Thêm ảnh trang chapter
                </label>
                <Dragger
                  multiple
                  accept="image/png,image/jpeg,image/jpg,image/webp,.png,.jpg,.jpeg,.webp"
                  beforeUpload={handleBeforeUpload}
                  disabled={creatingEmpty || upload.phase === "finishing"}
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
                    <UploadCloudIcon size={36} />
                  </p>
                  <p style={{ fontSize: 14, fontWeight: 600, margin: "0 0 4px", color: "var(--crt-text)" }}>
                    Click hoặc kéo thả ảnh vào đây
                  </p>
                  <p style={{ fontSize: 12, color: "var(--crt-text-muted)", margin: 0 }}>
                    Hỗ trợ nhiều ảnh • Có thể bấm "Lưu" để tạo sẵn thư mục trước
                  </p>
                </Dragger>
              </div>
            </Card>

            {/* Thẻ thống kê: Tổng số trang (xanh lá nổi bật) */}
            <Card
              bordered
              style={{
                background: "var(--crt-ok-bg)",
                borderColor: "rgba(82, 196, 26, 0.3)",
                borderRadius: 12,
                textAlign: "center",
              }}
              bodyStyle={{ padding: "20px 16px" }}
            >
              <div style={{ fontSize: 14, color: "var(--crt-text-muted)", marginBottom: 4 }}>
                Tổng số trang
              </div>
              <div
                style={{
                  fontSize: 48,
                  fontWeight: 800,
                  color: "var(--crt-green)",
                  lineHeight: 1.1,
                }}
              >
                {images.length}
              </div>
              {images.length === 0 && (
                <div style={{ fontSize: 12, color: "var(--crt-muted)", marginTop: 6 }}>
                  (Sẽ tạo sẵn thư mục Google Drive)
                </div>
              )}
            </Card>
          </div>
        </Col>

        {/* Cột phải: Sắp xếp thứ tự trang (kéo thả) */}
        <Col xs={24} md={14} lg={16} xl={17} xxl={19}>
          <Card
            bordered
            title={
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                <span style={{ fontSize: 16, fontWeight: 600 }}>
                  Sắp xếp thứ tự trang (kéo thả)
                </span>
                {images.length > 0 && (
                  <span style={{ fontSize: 13, color: "var(--crt-text-muted)", fontWeight: 400 }}>
                    Kéo thả để thay đổi vị trí • {images.length} trang
                  </span>
                )}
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
            {images.length === 0 ? (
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
                  Bạn có thể kéo thả ảnh vào khung bên trái, hoặc bấm <b>"Lưu chapter"</b> để tạo sẵn thư mục trống trên Google Drive
                </div>
              </div>
            ) : (
              <>
              <div style={{ marginBottom: 12 }}>
                <UploadStatusSummary statuses={images.map((img) => img.status)} />
              </div>
              <DndContext
                sensors={sensors}
                collisionDetection={closestCenter}
                onDragEnd={handleDragEnd}
              >
                <SortableContext
                  items={images.map((item) => item.id)}
                  strategy={rectSortingStrategy}
                >
                  <div
                    style={{
                      display: "grid",
                      gridTemplateColumns: "repeat(auto-fill, minmax(170px, 1fr))",
                      gap: 16,
                    }}
                  >
                    {images.map((img, index) => (
                      <SortablePreviewImageCard
                        key={img.id}
                        item={img}
                        index={index}
                        upload={upload}
                      />
                    ))}
                  </div>
                </SortableContext>
              </DndContext>
              </>
            )}
          </Card>
        </Col>
      </Row>
    </div>
  );
}
