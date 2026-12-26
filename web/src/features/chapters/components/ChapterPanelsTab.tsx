import {
  LoadingOutlined,
  ScissorOutlined,
  SortAscendingOutlined,
} from "@ant-design/icons";
import {
  closestCenter,
  DndContext,
  type DragEndEvent,
  PointerSensor,
  useSensor,
  useSensors,
} from "@dnd-kit/core";
import {
  arrayMove,
  SortableContext,
  verticalListSortingStrategy,
} from "@dnd-kit/sortable";
import {
  Alert,
  Button,
  Card,
  Col,
  Dropdown,
  Empty,
  type MenuProps,
  message,
  Modal,
  Popconfirm,
  Progress,
  Row,
  Space,
  Tag,
  Typography,
} from "antd";
import { ApiError, errorMessage } from "@crt/shared";
import { useQueryClient } from "@tanstack/react-query";
import React, { useCallback, useEffect, useMemo, useState } from "react";

import { useProject } from "../../projects/hooks/useProjects";
import { chapterApi } from "../api/chapterApi";
import { CHAPTER_QUERY_KEYS, useReorderPages } from "../hooks/useChapters";
import { useChapterDialogues } from "../hooks/useDialogues";
import {
  useChapterPanels,
  useExtractPagePanels,
  useLastExtractTask,
  useResumeRunningTask,
  usePagePanels,
  useReorderPanels,
  useTaskProgress,
  useTriggerExtractPanels,
  useUpdatePagePanels,
} from "../hooks/usePanels";
import type {
  Chapter,
  ChapterPage,
  ChapterPanel,
  LivePageResult,
  PagePanelItem,
  PipelineTask,
} from "../types";
import { PanelCanvasEditor } from "./PanelCanvasEditor";
import { PanelLivePreview } from "./PanelLivePreview";
import { SortablePageFilmstripItem } from "./SortablePageFilmstripItem";
import { SortablePanelCard } from "./SortablePanelCard";

const { Text } = Typography;

/** Dòng lý do dễ đọc: bỏ traceback, lấy dòng cuối (tên lỗi + nội dung), cắt bớt nếu quá dài. */
function shortReason(text?: string | null, max = 200): string {
  const lines = (text ?? "").split("\n").map((l) => l.trim()).filter(Boolean);
  const line = lines[lines.length - 1] ?? "không rõ";
  return line.length > max ? `${line.slice(0, max)}…` : line;
}

function formatTime(iso?: string | null): string {
  return iso ? new Date(iso).toLocaleString("vi-VN") : "";
}

// Mảng rỗng cố định: `= []` tạo mảng mới mỗi lần render làm useEffect đồng bộ chạy lặp vô hạn
const NO_PANELS: ChapterPanel[] = [];

interface Props {
  chapter: Chapter;
  pages: ChapterPage[];
  canEdit: boolean;
  onDirtyChange?: (dirty: boolean) => void;
}

export const ChapterPanelsTab: React.FC<Props> = ({ chapter, pages, canEdit, onDirtyChange }) => {
  const [selectedPageId, setSelectedPageId] = useState<number | null>(
    pages.length > 0 ? pages[0].id : null
  );

  // Mở thẳng tab này thì danh sách trang tải xong sau; trang đang chọn cũng có thể vừa bị xoá
  useEffect(() => {
    if (pages.length > 0 && !pages.some((p) => p.id === selectedPageId)) {
      setSelectedPageId(pages[0].id);
    }
  }, [pages, selectedPageId]);

  // Task đang chạy
  const [activeTaskId, setActiveTaskId] = useState<string | null>(null);
  // Trang nằm trong lần cắt đang chạy (cả chapter, hoặc chỉ các trang lỗi khi cắt lại)
  const [runPageIds, setRunPageIds] = useState<number[]>([]);

  // Queries
  const { data: project } = useProject(chapter.project_id);
  const chapterPanelsQuery = useChapterPanels(chapter.id);
  const { data: chapterPanels = NO_PANELS, refetch: refetchChapterPanels } = chapterPanelsQuery;
  const pagePanelsQuery = usePagePanels(selectedPageId);
  const { data: pagePanels = NO_PANELS, refetch: refetchPagePanels } = pagePanelsQuery;
  // Lời thoại (M06) gắn với panel: cắt lại / xoá panel sẽ xoá theo -> cần hỏi xác nhận trước
  const dialoguesQuery = useChapterDialogues(chapter.id);
  const { data: chapterDialogues = [], refetch: refetchDialogues } = dialoguesQuery;
  const loadError = chapterPanelsQuery.error ?? pagePanelsQuery.error ?? dialoguesQuery.error;
  const dialogueCountByPanel = useMemo(() => {
    const map = new Map<number, number>();
    for (const d of chapterDialogues) {
      map.set(d.chapter_panel_id, (map.get(d.chapter_panel_id) || 0) + 1);
    }
    return map;
  }, [chapterDialogues]);
  const countDialogues = useCallback(
    (panelIds: number[]) => panelIds.reduce((sum, id) => sum + (dialogueCountByPanel.get(id) || 0), 0),
    [dialogueCountByPanel],
  );
  const confirmDialogueLoss = (count: number, action: string) =>
    new Promise<boolean>((resolve) => {
      // Chưa tải được lời thoại thì không biết có mất gì không: vẫn phải hỏi
      const unknown = !dialoguesQuery.data;
      if (count === 0 && !unknown) {
        resolve(true);
        return;
      }
      Modal.confirm({
        title: unknown
          ? `${action} có thể xoá câu thoại (chưa tải được danh sách câu thoại)`
          : `${action} sẽ xoá ${count} câu thoại`,
        content:
          "Các câu thoại đã nhận diện / chỉnh sửa ở bước Lời thoại (Module 06) của những khung tranh này sẽ bị xoá và không khôi phục được. Tiếp tục?",
        okText: "Vẫn tiếp tục",
        okButtonProps: { danger: true },
        cancelText: "Huỷ",
        onOk: () => resolve(true),
        onCancel: () => resolve(false),
      });
    });

  // Mutations
  const queryClient = useQueryClient();
  const extractMutation = useTriggerExtractPanels(chapter.id);
  const extractSinglePageMutation = useExtractPagePanels(chapter.id, selectedPageId);
  const updatePageMutation = useUpdatePagePanels(selectedPageId || 0, chapter.id);
  const reorderMutation = useReorderPanels(chapter.id);
  const reorderPagesMutation = useReorderPages(chapter.id);

  // Danh sách trang cục bộ (local state phục vụ kéo thả & sắp xếp)
  const [localPages, setLocalPages] = useState<ChapterPage[]>([]);
  const [hasPageOrderChanged, setHasPageOrderChanged] = useState(false);

  useEffect(() => {
    setLocalPages(pages);
    setHasPageOrderChanged(false);
  }, [pages]);

  // Cấu hình Sensor kéo thả cho pages
  const pageSensors = useSensors(
    useSensor(PointerSensor, {
      activationConstraint: {
        distance: 5,
      },
    })
  );

  const handleSavePageOrder = async () => {
    const pageIds = localPages.map((p) => p.id);
    try {
      await reorderPagesMutation.mutateAsync(pageIds);
      message.success("Đã lưu thứ tự các trang thành công!");
      setHasPageOrderChanged(false);
      queryClient.invalidateQueries({ queryKey: CHAPTER_QUERY_KEYS.pages(chapter.id) });
      queryClient.invalidateQueries({ queryKey: ["chapters", chapter.id, "panels"] });
      refetchChapterPanels();
    } catch (err) {
      message.error(`Lỗi khi lưu thứ tự trang: ${errorMessage(err)}`);
    }
  };

  const handleResetPageOrder = () => {
    setLocalPages(pages);
    setHasPageOrderChanged(false);
  };

  const handleMovePage = (fromIndex: number, toIndex: number) => {
    if (toIndex < 0 || toIndex >= localPages.length) return;
    const updated = arrayMove(localPages, fromIndex, toIndex).map((p, idx) => ({
      ...p,
      page_number: idx + 1,
    }));
    setLocalPages(updated);
    setHasPageOrderChanged(true);
  };

  const handleDragEndPages = (event: DragEndEvent) => {
    const { active, over } = event;
    if (over && active.id !== over.id) {
      const oldIndex = localPages.findIndex((p) => p.id === active.id);
      const newIndex = localPages.findIndex((p) => p.id === over.id);
      if (oldIndex !== -1 && newIndex !== -1) {
        const updated = arrayMove(localPages, oldIndex, newIndex).map((p, idx) => ({
          ...p,
          page_number: idx + 1,
        }));
        setLocalPages(updated);
        setHasPageOrderChanged(true);
      }
    }
  };

  // Menu sắp xếp nhanh danh sách trang
  const pageSortMenuItems: MenuProps["items"] = [
    {
      key: "natural",
      label: "Tự nhiên theo tên file gốc (1, 2, 10...)",
      onClick: () => {
        const sorted = [...localPages]
          .sort((a, b) =>
            (a.original_filename || "").localeCompare(b.original_filename || "", undefined, {
              numeric: true,
              sensitivity: "base",
            })
          )
          .map((p, idx) => ({ ...p, page_number: idx + 1 }));
        setLocalPages(sorted);
        setHasPageOrderChanged(true);
      },
    },
    {
      key: "reverse",
      label: "Đảo ngược thứ tự (Trang cuối lên đầu)",
      onClick: () => {
        const reversed = [...localPages].reverse().map((p, idx) => ({ ...p, page_number: idx + 1 }));
        setLocalPages(reversed);
        setHasPageOrderChanged(true);
      },
    },
  ];

  // Danh sách panel trang đang chọn (local state phục vụ kéo thả)
  const [localPanels, setLocalPanels] = useState<ChapterPanel[]>([]);
  const [hasPanelOrderChanged, setHasPanelOrderChanged] = useState(false);
  const dirty = hasPageOrderChanged || hasPanelOrderChanged;
  useEffect(() => onDirtyChange?.(dirty), [dirty, onDirtyChange]);

  useEffect(() => {
    setLocalPanels(pagePanels);
    setHasPanelOrderChanged(false);
  }, [pagePanels]);

  // Cấu hình Sensor kéo thả mượt mà
  const sensors = useSensors(
    useSensor(PointerSensor, {
      activationConstraint: {
        distance: 5,
      },
    })
  );

  const handleSavePanelOrder = async () => {
    if (!selectedPageId) return;
    const newPageIds = localPanels.map((p) => p.id);
    const newFullIds: number[] = [];
    let pageInserted = false;

    for (const cp of chapterPanels) {
      if (cp.chapter_page_id === selectedPageId) {
        if (!pageInserted) {
          newFullIds.push(...newPageIds);
          pageInserted = true;
        }
      } else {
        newFullIds.push(cp.id);
      }
    }

    try {
      await reorderMutation.mutateAsync(newFullIds);
      message.success("Đã lưu thứ tự các panel thành công!");
      setHasPanelOrderChanged(false);
      refetchChapterPanels();
      refetchPagePanels();
    } catch (err) {
      message.error(`Lỗi khi lưu thứ tự panel: ${errorMessage(err)}`);
    }
  };

  const handleResetPanelOrder = () => {
    setLocalPanels(pagePanels);
    setHasPanelOrderChanged(false);
  };

  const handleMove = (fromIndex: number, toIndex: number) => {
    if (toIndex < 0 || toIndex >= localPanels.length) return;
    const updated = arrayMove(localPanels, fromIndex, toIndex).map((p, idx) => ({
      ...p,
      panel_index_in_page: idx + 1,
    }));
    setLocalPanels(updated);
    setHasPanelOrderChanged(true);
  };

  const handleDragEnd = (event: DragEndEvent) => {
    const { active, over } = event;
    if (over && active.id !== over.id) {
      const oldIndex = localPanels.findIndex((p) => p.id === active.id);
      const newIndex = localPanels.findIndex((p) => p.id === over.id);
      if (oldIndex !== -1 && newIndex !== -1) {
        const updated = arrayMove(localPanels, oldIndex, newIndex).map((p, idx) => ({
          ...p,
          panel_index_in_page: idx + 1,
        }));
        setLocalPanels(updated);
        setHasPanelOrderChanged(true);
      }
    }
  };

  // WebSocket / Polling progress
  const handleCompleted = useCallback((done: PipelineTask) => {
    const failed: unknown[] = done?.result?.failed_pages ?? [];
    if (failed.length > 0) {
      message.warning(
        `Cắt khung xong, nhưng có ${failed.length} trang lỗi sau 3 lần thử. Bấm "Cắt lại các trang lỗi".`,
      );
    } else {
      message.success("Quá trình cắt khung tranh đã hoàn thành!");
    }
    // Mọi dữ liệu của chapter: khung, trang, trạng thái, và lời thoại của khung cũ đã bị xoá theo
    queryClient.invalidateQueries({ queryKey: CHAPTER_QUERY_KEYS.detail(chapter.id) });
    queryClient.invalidateQueries({ queryKey: ["chapter-pages"] });
    refetchChapterPanels();
    refetchPagePanels();
  }, [chapter.id, queryClient, refetchChapterPanels, refetchPagePanels]);

  const handleFailed = useCallback(
    (errorText: string) => {
      message.error(`Cắt khung tranh thất bại: ${errorText.split("\n")[0]}`);
      queryClient.invalidateQueries({ queryKey: ["chapters", chapter.id, "tasks"] });
    queryClient.invalidateQueries({ queryKey: CHAPTER_QUERY_KEYS.pages(chapter.id) });
      queryClient.invalidateQueries({ queryKey: ["chapter-pages"] });
    },
    [chapter.id, queryClient],
  );

  const taskProgress = useTaskProgress(activeTaskId, handleCompleted, handleFailed);

  const isProcessing =
    taskProgress?.status === "processing" ||
    taskProgress?.status === "pending" ||
    extractMutation.isPending;

  // Bản đồ đếm số panel theo page_id
  const panelCountByPage = useMemo(() => {
    const map = new Map<number, number>();
    for (const p of chapterPanels) {
      map.set(p.chapter_page_id, (map.get(p.chapter_page_id) || 0) + 1);
    }
    return map;
  }, [chapterPanels]);

  // Trang đang chọn
  const selectedPage = useMemo(() => {
    return pages.find((p) => p.id === selectedPageId) || null;
  }, [pages, selectedPageId]);

  const handleCancelTask = async () => {
    if (!activeTaskId) return;
    try {
      await chapterApi.cancelTask(activeTaskId);
      setActiveTaskId(null);
      message.info("Đã huỷ tác vụ cắt khung tranh");
      queryClient.invalidateQueries({ queryKey: ["chapters", chapter.id] });
    } catch (err) {
      message.error(`Không huỷ được tác vụ: ${errorMessage(err)}`);
    }
  };

  // Trang cắt khung lỗi (sau 3 lần thử) -> cho cắt lại riêng các trang này
  const failedPages = useMemo(() => pages.filter((p) => p.panel_status === "error"), [pages]);

  // Lần cắt trước có lỗi -> giữ 1 thông báo cố định ở đáy (không lỗi thì không hiện gì)
  const lastExtractQuery = useLastExtractTask(chapter.id);
  const lastExtract = lastExtractQuery.data;
  // Tải lại trang khi đang cắt: theo dõi tiếp (thanh tiến độ + kết quả từng trang)
  useResumeRunningTask(lastExtractQuery, activeTaskId, setActiveTaskId);
  const lastRunFailed = lastExtract?.status === "error";
  const showLastError = !isProcessing && (lastRunFailed || failedPages.length > 0);

  // Kết quả từng trang gửi kèm tiến độ khi đang cắt (bản xem trước, chưa lưu DB)
  const liveResult = isProcessing && taskProgress?.result?.live ? taskProgress.result : null;
  const liveByPage = useMemo(() => {
    const map = new Map<number, LivePageResult | "waiting">();
    if (!isProcessing) return map;
    const ids: number[] = liveResult?.run_page_ids ?? runPageIds;
    for (const id of ids) map.set(id, "waiting");
    for (const p of (liveResult?.pages ?? []) as LivePageResult[]) map.set(p.page_id, p);
    return map;
  }, [isProcessing, liveResult, runPageIds]);
  const selectedLive = selectedPage ? liveByPage.get(selectedPage.id) : undefined;

  const handleRetryFailedPages = async () => {
    const ids = failedPages.map((p) => p.id);
    const lost = countDialogues(chapterPanels.filter((p) => ids.includes(p.chapter_page_id)).map((p) => p.id));
    if (!(await confirmDialogueLoss(lost, "Cắt lại các trang lỗi"))) return;
    try {
      setRunPageIds(ids);
      const task = await extractMutation.mutateAsync(ids);
      setActiveTaskId(task.task_id);
      message.info(`Đang cắt lại ${ids.length} trang lỗi...`);
    } catch (err) {
      message.error(`Không thể cắt lại các trang lỗi: ${errorMessage(err)}`);
    }
  };

  const handleStartExtraction = async () => {
    try {
      setRunPageIds(pages.map((p) => p.id));
      const task = await extractMutation.mutateAsync(undefined);
      setActiveTaskId(task.task_id);
      message.info("Đã gửi yêu cầu cắt khung tranh sang Worker AI...");
    } catch (err) {
      message.error(`Không thể khởi động tác vụ cắt khung: ${errorMessage(err)}`);
    }
  };

  const handleExtractSinglePage = async () => {
    if (!selectedPageId) return;
    const lost = countDialogues(pagePanels.map((p) => p.id));
    if (!(await confirmDialogueLoss(lost, "Cắt lại trang này"))) return;
    try {
      await extractSinglePageMutation.mutateAsync();
      message.success(`Đã tự động cắt lại trang ${selectedPage?.page_number || ""} thành công!`);
      refetchChapterPanels();
      refetchPagePanels();
      refetchDialogues();
    } catch (err) {
      message.error(`Lỗi khi tự động cắt trang này: ${errorMessage(err)}`);
    }
  };

  const handleSavePagePanels = async (newPanels: PagePanelItem[]) => {
    if (!selectedPageId) return;
    // Panel giữ nguyên id thì lời thoại được giữ; chỉ panel bị xoá mới mất lời thoại
    const keptIds = new Set(newPanels.map((p) => p.id).filter(Boolean));
    const removedIds = pagePanels.map((p) => p.id).filter((id) => !keptIds.has(id));
    if (!(await confirmDialogueLoss(countDialogues(removedIds), "Xoá khung tranh"))) {
      throw new ApiError(0, "cancelled", "Đã huỷ, chưa lưu thay đổi");
    }
    await updatePageMutation.mutateAsync(newPanels);
    refetchChapterPanels();
    refetchPagePanels();
    refetchDialogues();
  };

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
      {loadError && (
        <Alert
          type="error"
          showIcon
          message={`Chưa tải đủ dữ liệu khung tranh. ${errorMessage(loadError)}`}
          action={
            <Button
              onClick={() => {
                void refetchChapterPanels();
                if (selectedPageId) void refetchPagePanels();
                void refetchDialogues();
              }}
            >
              Thử lại
            </Button>
          }
        />
      )}
      {/* 1. Header Toolbar & Progress Bar */}
      <Card bodyStyle={{ padding: "12px 20px" }}>
        <Row justify="space-between" align="middle" gutter={[16, 16]}>
          <Col>
            <Space size="middle" wrap>
              <span style={{ fontWeight: 600, fontSize: 16 }}>
                Cắt khung tranh (Module 05)
              </span>
              <Tag color="blue">{pages.length} trang ảnh</Tag>
              <Tag color="purple">{chapterPanels.length} khung đã nhận diện</Tag>
              {selectedPage && (
                <Tag color="default">
                  Trang {selectedPage.page_number} ({selectedPage.width}x{selectedPage.height}px)
                </Tag>
              )}
            </Space>
          </Col>
          <Col>
            <Space>
              {canEdit && failedPages.length > 0 && (
                <Button danger disabled={isProcessing} onClick={handleRetryFailedPages}>
                  Cắt lại {failedPages.length} trang lỗi
                </Button>
              )}
              {canEdit && (
                <Popconfirm
                  title={
                    chapterPanels.length > 0
                      ? "Cắt lại toàn bộ Chapter?"
                      : "Cắt khung tranh tự động toàn bộ chapter?"
                  }
                  description={
                    chapterPanels.length > 0
                      ? `Hệ thống sẽ chạy lại thuật toán OpenCV và ghi đè lại toàn bộ khung tranh của ${pages.length} trang.${
                          chapterDialogues.length > 0
                            ? ` ⚠ Toàn bộ ${chapterDialogues.length} câu thoại (Module 06) sẽ bị xoá.`
                            : ""
                        }`
                      : `Hệ thống sẽ chạy thuật toán OpenCV nhận diện và crop từng khung tranh của ${pages.length} trang.`
                  }
                  onConfirm={handleStartExtraction}
                  okText={chapterPanels.length > 0 ? "Cắt lại" : "Bắt đầu"}
                  cancelText="Huỷ"
                  disabled={!canEdit || isProcessing || pages.length === 0}
                >
                  <Button
                    type="primary"
                    icon={isProcessing ? <LoadingOutlined /> : <ScissorOutlined />}
                    loading={isProcessing}
                    disabled={!canEdit || pages.length === 0}
                    style={{
                      background: "linear-gradient(135deg, #ff7a18 0%, #af002d 100%)",
                      border: "none",
                    }}
                  >
                    {isProcessing
                      ? "Đang xử lý cắt khung..."
                      : chapterPanels.length > 0
                        ? "Cắt lại toàn bộ Chapter"
                        : "Tự động cắt toàn bộ Chapter"}
                  </Button>
                </Popconfirm>
              )}
            </Space>
          </Col>
        </Row>

        {/* Thông báo hoàn thành 100% */}
        {taskProgress?.status === "completed" && (
          <div style={{ marginTop: 14 }}>
            <Alert
              type="success"
              showIcon
              closable
              message={`✅ Hoàn tất bóc tách tự động: Đã nhận diện thành công ${chapterPanels.length} khung tranh trên toàn bộ chapter.`}
            />
          </div>
        )}

        {/* Thanh Progress Bar thời gian thực khi đang chạy */}
        {isProcessing && (
          <div style={{ marginTop: 14 }}>
            <Alert
              type="info"
              showIcon
              message={
                <div>
                  <Space style={{ marginBottom: 4 }}>
                    <Text strong>Tiến độ xử lý:</Text>
                    <Text>{taskProgress?.stage_message || "Đang xếp hàng chờ worker-ai..."}</Text>
                    {canEdit && activeTaskId && (
                      <Popconfirm
                        title="Huỷ tác vụ cắt khung?"
                        description="Khung tranh hiện có được giữ nguyên, kết quả đang cắt dở sẽ bị bỏ."
                        okText="Huỷ tác vụ"
                        okButtonProps={{ danger: true }}
                        cancelText="Không"
                        onConfirm={handleCancelTask}
                      >
                        <Button size="small" danger>
                          Huỷ tác vụ
                        </Button>
                      </Popconfirm>
                    )}
                  </Space>
                  <Progress
                    percent={taskProgress?.progress || 0}
                    status="active"
                    strokeColor={{ "0%": "#108ee9", "100%": "#87d068" }}
                  />
                </div>
              }
            />
          </div>
        )}

        {/* Lỗi của lần cắt gần nhất: còn hiện sau khi tải lại trang, tới khi cắt lại thành công */}
        {showLastError && (
          <div style={{ marginTop: 14 }}>
            <Alert
              type="error"
              showIcon
              message={
                lastRunFailed
                  ? `Lần cắt gần nhất thất bại${
                      formatTime(lastExtract?.finished_at || lastExtract?.updated_at)
                        ? ` (${formatTime(lastExtract?.finished_at || lastExtract?.updated_at)})`
                        : ""
                    }: ${shortReason(lastExtract?.stage_message || lastExtract?.error_message)}`
                  : `Có ${failedPages.length} trang cắt khung lỗi sau 3 lần thử (các trang này vẫn giữ khung cũ).`
              }
              description={
                failedPages.length > 0 ? (
                  <div>
                    {failedPages.slice(0, 5).map((p) => (
                      <div key={p.id}>
                        <Text strong>Trang {p.page_number}:</Text> {shortReason(p.panel_error)}
                      </div>
                    ))}
                    {failedPages.length > 5 && (
                      <Text type="secondary">… và {failedPages.length - 5} trang khác.</Text>
                    )}
                    {canEdit && (
                      <div style={{ marginTop: 6 }}>
                        <Text type="secondary">Bấm "Cắt lại {failedPages.length} trang lỗi" ở trên để thử lại.</Text>
                      </div>
                    )}
                  </div>
                ) : undefined
              }
            />
          </div>
        )}
      </Card>

      {/* 2. Khu vực làm việc chính (3 Cột) */}
      <Row gutter={16} style={{ minHeight: "72vh" }}>
        {/* Cột trái: Cuộn danh sách trang truyện (Filmstrip - Hỗ trợ kéo thả & đổi thứ tự trang) */}
        <Col span={5}>
          <Card
            title="Danh sách trang"
            extra={
              <Space size={4}>
                {hasPageOrderChanged && (
                  <>
                    <Button size="small" onClick={handleResetPageOrder}>
                      Huỷ
                    </Button>
                    <Button
                      size="small"
                      type="primary"
                      loading={reorderPagesMutation.isPending}
                      onClick={handleSavePageOrder}
                    >
                      Lưu trang
                    </Button>
                  </>
                )}
                {canEdit && (
                  <Dropdown menu={{ items: pageSortMenuItems }} trigger={["click"]}>
                    <Button size="small" icon={<SortAscendingOutlined />} title="Sắp xếp nhanh">
                      Xếp
                    </Button>
                  </Dropdown>
                )}
              </Space>
            }
            bodyStyle={{ padding: 8, maxHeight: "72vh", overflowY: "auto" }}
          >
            <div>
              {localPages.length === 0 ? (
                <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="Chưa có trang ảnh nào" />
              ) : (
                <DndContext
                  id="pages-dnd-context"
                  sensors={pageSensors}
                  collisionDetection={closestCenter}
                  onDragEnd={handleDragEndPages}
                >
                  <SortableContext
                    items={localPages.map((p) => p.id)}
                    strategy={verticalListSortingStrategy}
                  >
                    {localPages.map((p, idx) => {
                      const isSelected = p.id === selectedPageId;
                      const panelCount = panelCountByPage.get(p.id) || 0;
                      return (
                        <SortablePageFilmstripItem
                          key={p.id}
                          page={p}
                          isSelected={isSelected}
                          panelCount={panelCount}
                          index={idx}
                          total={localPages.length}
                          chapterId={chapter.id}
                          canEdit={canEdit}
                          onSelect={() => setSelectedPageId(p.id)}
                          onMoveUp={() => handleMovePage(idx, idx - 1)}
                          onMoveDown={() => handleMovePage(idx, idx + 1)}
                          liveStatus={liveByPage.get(p.id)}
                        />
                      );
                    })}
                  </SortableContext>
                </DndContext>
              )}
            </div>
          </Card>
        </Col>

        {/* Cột giữa: Interactive Canvas Editor */}
        <Col span={14}>
          {selectedPage && selectedLive ? (
            // Đang cắt cả chapter: xem khung mới của trang ngay khi trang đó xong
            <PanelLivePreview page={selectedPage} live={selectedLive === "waiting" ? null : selectedLive} />
          ) : (
            <PanelCanvasEditor
              page={selectedPage}
              panels={localPanels}
              onSave={handleSavePagePanels}
              isSaving={updatePageMutation.isPending}
              onExtractSinglePage={handleExtractSinglePage}
              isExtractingSinglePage={extractSinglePageMutation.isPending}
              readingDirection={project?.reading_direction}
            />
          )}
        </Col>

        {/* Cột phải: Preview các mảnh panel đã cắt (Kéo thả hoặc bấm nút để đổi thứ tự tuỳ ý) */}
        <Col span={5}>
          <Card
            title={`Panel trang ${selectedPage?.page_number || ""}`}
            extra={
              hasPanelOrderChanged ? (
                <Space size={4}>
                  <Button size="small" onClick={handleResetPanelOrder}>
                    Huỷ
                  </Button>
                  <Button
                    size="small"
                    type="primary"
                    loading={reorderMutation.isPending}
                    onClick={handleSavePanelOrder}
                  >
                    Lưu panel
                  </Button>
                </Space>
              ) : null
            }
            bodyStyle={{ padding: 10, maxHeight: "72vh", overflowY: "auto" }}
          >
            <div>
              {localPanels.length === 0 ? (
                <Empty
                  image={Empty.PRESENTED_IMAGE_SIMPLE}
                  description="Chưa có khung tranh nào"
                />
              ) : (
                <DndContext
                  id="panels-dnd-context"
                  sensors={sensors}
                  collisionDetection={closestCenter}
                  onDragEnd={handleDragEnd}
                >
                  <SortableContext
                    items={localPanels.map((p) => p.id)}
                    strategy={verticalListSortingStrategy}
                  >
                    {localPanels.map((panel, idx) => (
                      <SortablePanelCard
                        key={panel.id}
                        panel={panel}
                        index={idx}
                        total={localPanels.length}
                        chapterId={chapter.id}
                        canEdit={canEdit}
                        onMoveUp={() => handleMove(idx, idx - 1)}
                        onMoveDown={() => handleMove(idx, idx + 1)}
                      />
                    ))}
                  </SortableContext>
                </DndContext>
              )}
            </div>
          </Card>
        </Col>
      </Row>
    </div>
  );
};
