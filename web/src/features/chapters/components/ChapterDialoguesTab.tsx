import {
  BookOutlined,
  FileImageOutlined,
  PlusOutlined,
  ReloadOutlined,
  RobotOutlined,
  SaveOutlined,
} from "@ant-design/icons";
import { errorMessage, ListSkeleton } from "@crt/shared";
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
  Button,
  Card,
  Checkbox,
  Empty,
  message,
  Alert,
  Modal,
  Popconfirm,
  Progress,
  Radio,
  Space,
  Spin,
  Tag,
  Tooltip,
} from "antd";
import { useQueryClient } from "@tanstack/react-query";
import React, { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";

import {
  useChapterDialogues,
  useExtractSinglePageDialogues,
  useExtractSinglePanelDialogues,
  useOcrBox,
  useTriggerExtractDialogues,
  useUpdatePanelDialogues,
} from "../hooks/useDialogues";
import {
  useChapterPanels,
  useDeletePanel,
  useLastChapterTask,
  useReorderPanels,
  useResumeRunningTask,
  useTaskProgress,
} from "../hooks/usePanels";
import type {
  Chapter,
  ChapterPage,
  ChapterPanel,
  LivePanelResult,
  LivePanelStatus,
  PanelDialogue,
  PanelDialogueItem,
} from "../types";
import { DialogueCanvasViewer } from "./DialogueCanvasViewer";
import { chapterApi } from "../api/chapterApi";
import { DialogueGlossaryModal } from "./DialogueGlossaryModal";
import { DialogueLivePreview } from "./DialogueLivePreview";
import { SortableDialogueCard } from "./SortableDialogueCard";
import { SortableDialoguePanelItem } from "./SortableDialoguePanelItem";
import { UploadStatusSummary, type UploadStatus } from "./UploadStatusTag";

// Mảng rỗng cố định: `= []` tạo mảng mới mỗi lần render làm useEffect đồng bộ chạy lặp vô hạn
const NO_PANELS: ChapterPanel[] = [];
const NO_DIALOGUES: PanelDialogue[] = [];

interface Props {
  chapter: Chapter;
  pages: ChapterPage[];
  canEdit: boolean;
  /** Đã sang bước 3: chỉ còn sửa chữ, loại câu, thứ tự câu trong khung (D093) */
  locked?: boolean;
  onDirtyChange?: (dirty: boolean) => void;
}

interface LocalPageGroup {
  page: ChapterPage;
  panels: ChapterPanel[];
}

const KIND_OPTIONS = [
  { value: "speech", label: "🟢 Thoại (Speech)" },
  { value: "thought", label: "🔵 Suy nghĩ (Thought)" },
  { value: "narration", label: "🟡 Dẫn truyện (Narration)" },
  { value: "sfx", label: "⚪ Hiệu ứng (SFX)" },
];

export const ChapterDialoguesTab: React.FC<Props> = ({
  chapter,
  pages,
  canEdit,
  locked = false,
  onDirtyChange,
}) => {
  // Quét lại, thêm, xoá, di chuyển bong bóng và khung
  const canReshape = canEdit && !locked;
  const [selectedPanelId, setSelectedPanelId] = useState<number | null>(null);
  const [selectedDialogueIndex, setSelectedDialogueIndex] = useState<number | null>(null);
  // Câu đang rê chuột ở danh sách: bong bóng tương ứng trên ảnh sáng lên
  const [hoveredDialogueIndex, setHoveredDialogueIndex] = useState<number | null>(null);
  const rootRef = useRef<HTMLDivElement>(null);
  const dialogueListRef = useRef<HTMLDivElement>(null);

  // Modal từ điển Glossary
  const [isGlossaryModalOpen, setIsGlossaryModalOpen] = useState(false);

  // Modal cấu hình OCR
  const [isExtractModalOpen, setIsExtractModalOpen] = useState(false);
  const [ocrEngine, setOcrEngine] = useState<"auto" | "vietocr" | "tesseract">("auto");
  const [detectSfx, setDetectSfx] = useState(false);
  const [applyGlossary, setApplyGlossary] = useState(true);

  // Task tiến độ WebSocket
  const [activeTaskId, setActiveTaskId] = useState<string | null>(null);
  const queryClient = useQueryClient();
  // Khung nằm trong lần OCR đang chạy (cả chapter, hoặc chỉ các khung lỗi khi đọc lại)
  const [runPanelIds, setRunPanelIds] = useState<number[]>([]);

  // Queries
  const panelsQuery = useChapterPanels(chapter.id);
  const { data: panels = NO_PANELS, refetch: refetchPanels } = panelsQuery;
  const dialoguesQuery = useChapterDialogues(chapter.id);
  const { data: allChapterDialogues = NO_DIALOGUES, refetch: refetchChapterDialogues } =
    dialoguesQuery;
  const loadError = panelsQuery.error ?? dialoguesQuery.error;

  // Mutations
  const extractMutation = useTriggerExtractDialogues(chapter.id);
  const extractPageMutation = useExtractSinglePageDialogues(chapter.id);
  const extractPanelMutation = useExtractSinglePanelDialogues(chapter.id);
  const updateDialoguesMutation = useUpdatePanelDialogues(chapter.id, selectedPanelId || 0);
  const reorderPanelsMutation = useReorderPanels(chapter.id);
  const deletePanelMutation = useDeletePanel(chapter.id);
  const ocrBoxMutation = useOcrBox(chapter.id, selectedPanelId);

  // Trạng thái quét đơn trang & đơn khung
  const [rescanningPageId, setRescanningPageId] = useState<number | null>(null);
  const [rescanningPanelId, setRescanningPanelId] = useState<number | null>(null);

  // Trạng thái quét riêng 1 bong bóng thoại (mặc định tự quét khi vẽ luôn OFF theo yêu cầu)
  const [ocrRunningIndex, setOcrRunningIndex] = useState<number | null>(null);
  const [autoOcrOnDraw, setAutoOcrOnDraw] = useState(false);

  // Hỏi xác nhận trước thao tác làm mất lời thoại đã nhận diện / chỉnh sửa
  const confirmDialogueLoss = (count: number, title: string, content: string) =>
    new Promise<boolean>((resolve) => {
      if (count === 0) {
        resolve(true);
        return;
      }
      Modal.confirm({
        title,
        content,
        okText: "Vẫn tiếp tục",
        okButtonProps: { danger: true },
        cancelText: "Huỷ",
        onOk: () => resolve(true),
        onCancel: () => resolve(false),
      });
    });

  // Số câu thoại sẽ mất nếu đọc lại các khung này, tính cả câu đang sửa chưa lưu của khung đang mở
  const countDialoguesAtRisk = (panelIds: number[]) =>
    panelIds.reduce((sum, id) => {
      const saved = dialogueCountByPanel.get(id) || 0;
      const draft = id === selectedPanelId && isDirty ? localDialogues.length : 0;
      return sum + Math.max(saved, draft);
    }, 0);

  // Xóa khung tranh thừa
  // (Nút xoá đã có Popconfirm cảnh báo mất câu thoại trong SortableDialoguePanelItem)
  const handleDeletePanel = async (panelId: number, panelIndex: number) => {
    try {
      message.loading({ content: `Đang xóa khung #${panelIndex}...`, key: "del-panel" });
      await deletePanelMutation.mutateAsync(panelId);
      message.success({ content: `Đã xóa khung #${panelIndex}!`, key: "del-panel" });
      if (selectedPanelId === panelId) {
        setSelectedPanelId(null);
      }
      refetchPanels();
      refetchChapterDialogues();
    } catch (err) {
      message.error({ content: `Lỗi khi xóa khung: ${errorMessage(err)}`, key: "del-panel" });
    }
  };

  const handleRescanPage = async (pageId: number, pageNumber: number) => {
    const count = countDialoguesAtRisk(
      panels.filter((p) => p.chapter_page_id === pageId).map((p) => p.id),
    );
    const ok = await confirmDialogueLoss(
      count,
      `Quét lại Trang ${pageNumber} sẽ ghi đè ${count} câu thoại`,
      "Khung tranh của trang được cắt lại và toàn bộ câu thoại hiện có của trang (kể cả phần đã sửa tay) sẽ bị thay bằng kết quả mới.",
    );
    if (!ok) return;
    try {
      setRescanningPageId(pageId);
      message.loading({ content: `Đang xác định lại khung và quét chữ Trang ${pageNumber}...`, key: "rescan-op" });
      await extractPageMutation.mutateAsync({
        pageId,
        options: {
          ocr_engine: ocrEngine,
          detect_sfx: detectSfx,
          apply_glossary: applyGlossary,
        },
      });
      message.success({ content: `Đã xác định lại khung và quét chữ Trang ${pageNumber} thành công!`, key: "rescan-op" });
      // Khung cũ của trang đã bị thay: bỏ phần đang sửa dở của khung thuộc trang này
      if (panels.some((p) => p.id === selectedPanelIdRef.current && p.chapter_page_id === pageId)) {
        isDirtyRef.current = false;
        setIsDirty(false);
        setSelectedPanelId(null);
      }
      refetchPanels();
      refetchChapterDialogues();
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : "Không xác định";
      message.error({ content: `Lỗi khi quét lại trang: ${msg}`, key: "rescan-op" });
    } finally {
      setRescanningPageId(null);
    }
  };

  const handleRescanPanel = async (panelId: number, panelIndex: number) => {
    if (!(await confirmLeavePanel(panelId))) return;
    const count = countDialoguesAtRisk([panelId]);
    const ok = await confirmDialogueLoss(
      count,
      `Quét lại Khung #${panelIndex} sẽ ghi đè ${count} câu thoại`,
      "Các câu thoại hiện có của khung này (kể cả phần đã sửa tay) sẽ bị thay bằng kết quả OCR mới.",
    );
    if (!ok) return;
    try {
      setRescanningPanelId(panelId);
      setSelectedPanelId(panelId);
      message.loading({ content: `Đang quét lại chữ trong Khung #${panelIndex}...`, key: "rescan-op" });
      const newDialogues = await extractPanelMutation.mutateAsync({
        panelId,
        options: {
          ocr_engine: ocrEngine,
          detect_sfx: detectSfx,
          apply_glossary: applyGlossary,
        },
      });
      message.success({ content: `Đã quét lại chữ Khung #${panelIndex} thành công!`, key: "rescan-op" });
      if (selectedPanelIdRef.current === panelId && Array.isArray(newDialogues)) {
        isDirtyRef.current = false;
        setIsDirty(false);
        setLocalDialogues(
          newDialogues.map((d) => ({
            id: d.id,
            dialogue_order: d.dialogue_order,
            bbox_x: d.bbox_x,
            bbox_y: d.bbox_y,
            bbox_width: d.bbox_width,
            bbox_height: d.bbox_height,
            polygon_points: d.polygon_points,
            kind: d.kind,
            clean_text: d.clean_text,
            source_text: d.source_text,
            ocr_confidence: d.ocr_confidence,
            ocr_engine: d.ocr_engine,
          }))
        );
      }
      refetchChapterDialogues();
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : "Không xác định";
      message.error({ content: `Lỗi khi quét lại chữ: ${msg}`, key: "rescan-op" });
    } finally {
      setRescanningPanelId(null);
    }
  };

  // Bản đồ trang: pageId -> ChapterPage
  const pageMap = useMemo(() => {
    const map = new Map<number, ChapterPage>();
    for (const page of pages) {
      map.set(page.id, page);
    }
    return map;
  }, [pages]);

  // Cấu trúc phân cấp Cha (Trang) -> Con (Các khung tranh trong trang)
  const [localGroups, setLocalGroups] = useState<LocalPageGroup[]>([]);
  const [hasPanelOrderChanged, setHasPanelOrderChanged] = useState(false);

  // Cập nhật cấu trúc nhóm từ remote panels & pages
  useEffect(() => {
    const groups: LocalPageGroup[] = [];
    for (const page of pages) {
      const pagePanels = panels
        .filter((p) => p.chapter_page_id === page.id)
        .sort((a, b) => a.panel_index_in_page - b.panel_index_in_page);
      if (pagePanels.length > 0) {
        groups.push({ page, panels: pagePanels });
      }
    }
    setLocalGroups(groups);
    setHasPanelOrderChanged(false);
  }, [pages, panels]);

  // Tự động chọn panel đầu tiên khi danh sách panels tải xong
  useEffect(() => {
    // Khung đang chọn đã bị thay (cắt / quét lại): chọn lại khung đầu
    const exists = panels.some((p) => p.id === selectedPanelId);
    if (localGroups.length > 0 && !exists) {
      const firstPanel = localGroups[0].panels[0];
      if (firstPanel) {
        setSelectedPanelId(firstPanel.id);
      }
    }
  }, [localGroups, panels, selectedPanelId]);

  // Sensor hỗ trợ kéo thả dnd-kit
  const sensors = useSensors(
    useSensor(PointerSensor, {
      activationConstraint: {
        distance: 5,
      },
    })
  );

  // Đổi thứ tự khi kéo thả trong 1 trang
  const handleDragEndPanels = (event: DragEndEvent, pageId: number) => {
    const { active, over } = event;
    if (!over || active.id === over.id) return;

    setLocalGroups((prevGroups) =>
      prevGroups.map((g) => {
        if (g.page.id !== pageId) return g;
        const oldIdx = g.panels.findIndex((p) => p.id === active.id);
        const newIdx = g.panels.findIndex((p) => p.id === over.id);
        if (oldIdx === -1 || newIdx === -1) return g;

        const reordered = arrayMove(g.panels, oldIdx, newIdx).map((p, idx) => ({
          ...p,
          panel_index_in_page: idx + 1,
        }));
        return { ...g, panels: reordered };
      })
    );
    setHasPanelOrderChanged(true);
  };

  // Đổi thứ tự qua nút bấm Mũi tên Lên / Xuống
  const handleMovePanel = (pageId: number, fromIdx: number, toIdx: number) => {
    setLocalGroups((prevGroups) =>
      prevGroups.map((g) => {
        if (g.page.id !== pageId) return g;
        if (toIdx < 0 || toIdx >= g.panels.length) return g;

        const reordered = arrayMove(g.panels, fromIdx, toIdx).map((p, idx) => ({
          ...p,
          panel_index_in_page: idx + 1,
        }));
        return { ...g, panels: reordered };
      })
    );
    setHasPanelOrderChanged(true);
  };

  // Xác nhận lưu thứ tự khung tranh mới vào database
  const handleSavePanelOrder = async () => {
    const allPanelIds = localGroups.flatMap((g) => g.panels.map((p) => p.id));
    try {
      await reorderPanelsMutation.mutateAsync(allPanelIds);
      message.success("Đã lưu sắp xếp thứ tự khung tranh thành công!");
      setHasPanelOrderChanged(false);
      refetchPanels();
      refetchChapterDialogues();
    } catch (err) {
      message.error(`Lỗi khi lưu thứ tự khung tranh: ${errorMessage(err)}`);
    }
  };

  // Huỷ bỏ sắp xếp, hoàn lại trạng thái ban đầu
  const handleResetPanelOrder = () => {
    const groups: LocalPageGroup[] = [];
    for (const page of pages) {
      const pagePanels = panels
        .filter((p) => p.chapter_page_id === page.id)
        .sort((a, b) => a.panel_index_in_page - b.panel_index_in_page);
      if (pagePanels.length > 0) {
        groups.push({ page, panels: pagePanels });
      }
    }
    setLocalGroups(groups);
    setHasPanelOrderChanged(false);
  };

  // Danh sách thoại đang sửa cục bộ của Panel được chọn
  const [localDialogues, setLocalDialogues] = useState<PanelDialogueItem[]>([]);
  const localDialoguesRef = useRef(localDialogues);
  localDialoguesRef.current = localDialogues;
  const [isDirty, setIsDirty] = useState(false);
  const isDirtyRef = useRef(false);
  isDirtyRef.current = isDirty;
  const selectedPanelIdRef = useRef(selectedPanelId);
  selectedPanelIdRef.current = selectedPanelId;
  const syncedPanelIdRef = useRef<number | null>(null);

  // Còn thay đổi chưa lưu: trình duyệt hỏi lại trước khi đóng tab / F5
  useEffect(() => {
    if (!isDirty) return;
    const warn = (e: BeforeUnloadEvent) => {
      e.preventDefault();
      e.returnValue = "";
    };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [isDirty]);

  // Chuyển khung khi đang sửa dở: hỏi trước, vì phần chưa lưu sẽ mất
  const confirmLeavePanel = async (panelId: number) =>
    panelId === selectedPanelId ||
    !isDirty ||
    confirmDialogueLoss(
      1,
      "Lời thoại của khung đang mở chưa lưu",
      "Chuyển sang khung khác sẽ bỏ các thay đổi chưa lưu. Tiếp tục?",
    );
  const handleSelectPanel = async (panelId: number) => {
    if (await confirmLeavePanel(panelId)) setSelectedPanelId(panelId);
  };

  // Bản đồ thoại theo panel để lấy tức thì từ RAM (0ms) mà không phải đợi request mạng
  const dialoguesByPanelId = useMemo(() => {
    const map = new Map<number, typeof allChapterDialogues[0][]>();
    for (const d of allChapterDialogues) {
      const list = map.get(d.chapter_panel_id) || [];
      list.push(d);
      map.set(d.chapter_panel_id, list);
    }
    return map;
  }, [allChapterDialogues]);

  // Đồng bộ dữ liệu vào local state (lấy tức thì từ in-memory cache)
  useEffect(() => {
    // Cùng khung + đang sửa dở: không ghi đè (dữ liệu tải lại vì khung khác đổi, mạng có lại...)
    if (syncedPanelIdRef.current === selectedPanelId && isDirtyRef.current) return;
    const samePanel = syncedPanelIdRef.current === selectedPanelId;
    syncedPanelIdRef.current = selectedPanelId;
    if (!selectedPanelId) {
      setLocalDialogues([]);
      setIsDirty(false);
      return;
    }

    const inMemoryList = dialoguesByPanelId.get(selectedPanelId) || [];
    const mapped: PanelDialogueItem[] = inMemoryList.map((d) => ({
      id: d.id,
      dialogue_order: d.dialogue_order,
      bbox_x: d.bbox_x,
      bbox_y: d.bbox_y,
      bbox_width: d.bbox_width,
      bbox_height: d.bbox_height,
      polygon_points: d.polygon_points,
      kind: d.kind,
      clean_text: d.clean_text,
      source_text: d.source_text,
      ocr_confidence: d.ocr_confidence,
      ocr_engine: d.ocr_engine,
    }));
    setLocalDialogues(mapped);
    setIsDirty(false);
    // Cùng khung (vừa lưu xong): giữ câu đang chọn để sửa tiếp
    setSelectedDialogueIndex((prev) =>
      samePanel && prev !== null && prev < mapped.length ? prev : null,
    );
    setHoveredDialogueIndex(null);
  }, [selectedPanelId, dialoguesByPanelId]);

  // Đếm số thoại theo từng panel
  const dialogueCountByPanel = useMemo(() => {
    const map = new Map<number, number>();
    for (const d of allChapterDialogues) {
      map.set(d.chapter_panel_id, (map.get(d.chapter_panel_id) || 0) + 1);
    }
    return map;
  }, [allChapterDialogues]);

  // Theo dõi tiến độ task Celery qua WebSocket
  const task = useTaskProgress(
    activeTaskId,
    (done) => {
      const failed: { id: number }[] = done?.result?.failed_panels ?? [];
      if (failed.length > 0) {
        message.warning(
          `Nhận diện xong, nhưng có ${failed.length} khung lỗi sau 3 lần thử. Bấm "Đọc lại các khung lỗi".`,
        );
      } else {
        message.success("Nhận diện lời thoại & OCR hoàn tất!");
      }
      // Khung đang mở vừa được đọc lại: hiện kết quả mới thay cho phần sửa dở. Khung không nằm
      // trong lần chạy (đọc lại khung lỗi) hoặc OCR lỗi thì DB không đổi: giữ phần đang sửa.
      const openId = selectedPanelIdRef.current;
      const inRun = runPanelIds.length === 0 || runPanelIds.some((id) => id === openId);
      if (inRun && !failed.some((p) => p.id === openId)) {
        isDirtyRef.current = false;
        setIsDirty(false);
      }
      refetchChapterDialogues();
      refetchPanels();
      setActiveTaskId(null);
    },
    (errorText) => {
      message.error(`Nhận diện lời thoại thất bại: ${errorText.split("\n")[0]}`);
      setActiveTaskId(null);
      // Có thể hệ thống vừa tự chạy lại: hỏi lại task mới nhất để theo dõi tiếp
      queryClient.invalidateQueries({ queryKey: ["chapters", chapter.id, "tasks"] });
    },
  );

  // Tải lại trang khi đang OCR: theo dõi tiếp (thanh tiến độ + kết quả từng khung)
  const lastOcrQuery = useLastChapterTask(chapter.id, "ai.extract_dialogues");
  useResumeRunningTask(lastOcrQuery, activeTaskId, setActiveTaskId);

  // Khung OCR lỗi (sau 3 lần thử) -> cho đọc lại riêng các khung này
  const uncutPages = pages.filter(
    (pg) => pg.panel_status === "error" || !panels.some((p) => p.chapter_page_id === pg.id),
  ).length;
  const failedPanels = useMemo(() => panels.filter((p) => p.ocr_status === "error"), [panels]);

  const handleRetryFailedPanels = async () => {
    const ids = failedPanels.map((p) => p.id);
    const count = countDialoguesAtRisk(ids);
    const ok = await confirmDialogueLoss(
      count,
      `Đọc lại ${ids.length} khung lỗi sẽ ghi đè ${count} câu thoại`,
      "Các câu thoại hiện có của những khung này sẽ bị thay bằng kết quả OCR mới.",
    );
    if (!ok) return;
    try {
      setRunPanelIds(ids);
      const res = await extractMutation.mutateAsync({
        ocr_engine: ocrEngine,
        detect_sfx: detectSfx,
        apply_glossary: applyGlossary,
        panel_ids: ids,
      });
      setActiveTaskId(res.task_id);
      message.info(`Đang đọc lại ${ids.length} khung lỗi...`);
    } catch (err) {
      message.error(`Không thể đọc lại các khung lỗi: ${errorMessage(err)}`);
    }
  };

  const handleCancelTask = async () => {
    if (!activeTaskId) return;
    try {
      await chapterApi.cancelTask(activeTaskId);
      setActiveTaskId(null);
      message.info("Đã huỷ tác vụ nhận diện lời thoại. Lời thoại hiện có được giữ nguyên.");
    } catch (err) {
      message.error(`Không huỷ được tác vụ: ${errorMessage(err)}`);
    }
  };

  const handleStartExtraction = async () => {
    try {
      setRunPanelIds(panels.map((p) => p.id));
      const res = await extractMutation.mutateAsync({
        ocr_engine: ocrEngine,
        detect_sfx: detectSfx,
        apply_glossary: applyGlossary,
      });
      setIsExtractModalOpen(false);
      setActiveTaskId(res.task_id);
      message.info("Đã gửi tác vụ nhận diện lời thoại sang hàng đợi AI...");
    } catch (err) {
      message.error(`Lỗi khi kích hoạt nhận diện lời thoại: ${errorMessage(err)}`);
    }
  };

  const dialogueInput = (index: number) =>
    dialogueListRef.current?.querySelector<HTMLTextAreaElement>(
      `[data-dialogue-index="${index}"] textarea`,
    );

  const restoreCaretRef = useRef<{
    index: number;
    selectionStart: number;
    selectionEnd: number;
  } | null>(null);
  useLayoutEffect(() => {
    const caret = restoreCaretRef.current;
    if (!caret) return;
    restoreCaretRef.current = null;
    const box = dialogueInput(caret.index);
    box?.focus({ preventScroll: true });
    box?.setSelectionRange(caret.selectionStart, caret.selectionEnd);
  }, [localDialogues]);

  // Bấm bong bóng trên ảnh: cuộn danh sách tới câu đó và đặt con trỏ vào ô chữ
  const handleSelectFromCanvas = (index: number | null) => {
    setSelectedDialogueIndex(index);
    if (index === null) return;
    requestAnimationFrame(() => {
      dialogueListRef.current
        ?.querySelector(`[data-dialogue-index="${index}"]`)
        ?.scrollIntoView({ block: "nearest", behavior: "smooth" });
      dialogueInput(index)?.focus({ preventScroll: true });
    });
  };

  const handleSaveDialogues = async () => {
    if (!selectedPanelId) return;
    try {
      const saved = await updateDialoguesMutation.mutateAsync(localDialogues);
      message.success("Đã lưu lời thoại cho Panel!");
      if (selectedPanelIdRef.current !== selectedPanelId) return; // đã chuyển sang khung khác
      if (localDialoguesRef.current !== localDialogues) return; // sửa tiếp lúc chờ lưu: giữ, vẫn chưa lưu
      isDirtyRef.current = false;
      setIsDirty(false);
      // Lưu xong các câu có mã mới nên ô nhập được dựng lại: trả con trỏ về đúng chỗ đang gõ
      const typing = document.activeElement;
      if (typing instanceof HTMLTextAreaElement && dialogueListRef.current?.contains(typing)) {
        const index = Number(typing.closest<HTMLElement>("[data-dialogue-index]")?.dataset.dialogueIndex);
        const { selectionStart, selectionEnd } = typing;
        restoreCaretRef.current = { index, selectionStart, selectionEnd };
      }
      if (saved && Array.isArray(saved)) {
        setLocalDialogues(
          saved.map((d) => ({
            id: d.id,
            dialogue_order: d.dialogue_order,
            bbox_x: d.bbox_x,
            bbox_y: d.bbox_y,
            bbox_width: d.bbox_width,
            bbox_height: d.bbox_height,
            polygon_points: d.polygon_points,
            kind: d.kind,
            clean_text: d.clean_text,
            source_text: d.source_text,
            ocr_confidence: d.ocr_confidence,
            ocr_engine: d.ocr_engine,
          }))
        );
      }
      refetchChapterDialogues();
    } catch (err) {
      message.error(`Lỗi khi lưu lời thoại: ${errorMessage(err)}`);
    }
  };

  // Thêm một bong bóng mới từ Canvas hoặc nút bấm (hỗ trợ tự động OCR ngay khi vẽ xong)
  const handleAddBox = async (box: { bbox_x: number; bbox_y: number; bbox_width: number; bbox_height: number }) => {
    const nextOrder = localDialogues.length + 1;
    const newItem: PanelDialogueItem = {
      dialogue_order: nextOrder,
      bbox_x: box.bbox_x,
      bbox_y: box.bbox_y,
      bbox_width: box.bbox_width,
      bbox_height: box.bbox_height,
      kind: "speech",
      clean_text: "",
      source_text: "",
      ocr_confidence: 1.0,
      ocr_engine: "manual",
    };
    const newIdx = localDialogues.length;
    setLocalDialogues([...localDialogues, newItem]);
    handleSelectFromCanvas(newIdx);
    setIsDirty(true);

    // Nếu bật tuỳ chọn "Tự quét khi vẽ", tự động chạy OCR ngay cho vùng vừa vẽ
    if (autoOcrOnDraw && selectedPanelId) {
      try {
        setOcrRunningIndex(newIdx);
        message.loading({ content: `Đang quét chữ cho bong bóng #${nextOrder}...`, key: "ocr-box" });
        const res = await ocrBoxMutation.mutateAsync({
          bbox_x: box.bbox_x,
          bbox_y: box.bbox_y,
          bbox_width: box.bbox_width,
          bbox_height: box.bbox_height,
          ocr_engine: ocrEngine,
          apply_glossary: applyGlossary,
        });

        if (selectedPanelIdRef.current !== selectedPanelId) return; // đã chuyển sang khung khác
        if (res.text) {
          // Tìm theo toạ độ, không theo số thứ tự: có thể đã xoá / đổi chỗ câu khác trong lúc chờ
          setLocalDialogues((prev) =>
            prev.map((d) =>
              d.bbox_x === box.bbox_x &&
              d.bbox_y === box.bbox_y &&
              d.bbox_width === box.bbox_width &&
              d.bbox_height === box.bbox_height
                ? {
                    ...d,
                    clean_text: res.text,
                    source_text: res.text,
                    ocr_confidence: res.confidence,
                    ocr_engine: res.ocr_engine,
                  }
                : d,
            ),
          );
          message.success({
            content: `Đã nhận diện: "${res.text.slice(0, 30)}${res.text.length > 30 ? "..." : ""}"`,
            key: "ocr-box",
          });
        } else {
          message.info({ content: `Đã vẽ bong bóng #${nextOrder} (không thấy chữ trong vùng này)`, key: "ocr-box" });
        }
      } catch (err) {
        message.error({
          content: `Đã vẽ bong bóng nhưng chưa quét được chữ: ${errorMessage(err)}`,
          key: "ocr-box",
        });
      } finally {
        setOcrRunningIndex(null);
      }
    }
  };

  // Quét chữ OCR theo vùng bong bóng được chọn
  const handleRunOcrForBox = async (index: number) => {
    if (!selectedPanelId || index < 0 || index >= localDialogues.length) return;
    const item = localDialogues[index];
    try {
      setOcrRunningIndex(index);
      message.loading({ content: `Đang quét OCR chữ cho Bong bóng #${item.dialogue_order}...`, key: "ocr-box" });
      const res = await ocrBoxMutation.mutateAsync({
        bbox_x: item.bbox_x,
        bbox_y: item.bbox_y,
        bbox_width: item.bbox_width,
        bbox_height: item.bbox_height,
        ocr_engine: ocrEngine,
        apply_glossary: applyGlossary,
      });

      // Đã chuyển sang khung khác: bỏ kết quả, không ghi nhầm lời thoại của khung cũ vào khung mới
      if (selectedPanelIdRef.current !== selectedPanelId) return;
      // Dùng danh sách mới nhất: người dùng có thể đã sửa / xoá câu khác trong lúc chờ
      const target = (d: PanelDialogueItem) =>
        d.bbox_x === item.bbox_x &&
        d.bbox_y === item.bbox_y &&
        d.bbox_width === item.bbox_width &&
        d.bbox_height === item.bbox_height;
      setLocalDialogues((prev) =>
        prev.map((d) =>
          target(d)
            ? {
                ...d,
                clean_text: res.text || d.clean_text,
                source_text: res.text || d.source_text,
                ocr_confidence: res.confidence,
                ocr_engine: res.ocr_engine,
              }
            : d,
        ),
      );
      setIsDirty(true);
      if (res.text) {
        message.success({
          content: `Đã nhận diện chữ: "${res.text.slice(0, 30)}${res.text.length > 30 ? "..." : ""}"`,
          key: "ocr-box",
        });
      } else {
        message.info({ content: `Không nhận diện được chữ trong vùng bong bóng này`, key: "ocr-box" });
      }
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : "Không xác định";
      message.error({ content: `Lỗi khi quét chữ: ${msg}`, key: "ocr-box" });
    } finally {
      setOcrRunningIndex(null);
    }
  };

  // Thay đổi thuộc tính thoại
  const handleUpdateDialogueItem = (index: number, patch: Partial<PanelDialogueItem>) => {
    const updated = [...localDialogues];
    updated[index] = { ...updated[index], ...patch };
    setLocalDialogues(updated);
    setIsDirty(true);
  };

  // Xóa thoại
  const handleDeleteDialogueItem = (index: number) => {
    const filtered = localDialogues.filter((_, i) => i !== index).map((d, i) => ({
      ...d,
      dialogue_order: i + 1,
    }));
    setLocalDialogues(filtered);
    setIsDirty(true);
    setSelectedDialogueIndex(null);
  };

  // Kéo thả sắp xếp thứ tự lời thoại trong khung tranh
  const handleDragEndDialogues = (event: DragEndEvent) => {
    const { active, over } = event;
    if (!over || active.id === over.id) return;

    const oldIndex = localDialogues.findIndex(
      (d, idx) => (d.id ? `dlg-${d.id}` : `local-${idx}`) === active.id
    );
    const newIndex = localDialogues.findIndex(
      (d, idx) => (d.id ? `dlg-${d.id}` : `local-${idx}`) === over.id
    );
    if (oldIndex === -1 || newIndex === -1) return;

    const reordered = arrayMove(localDialogues, oldIndex, newIndex).map((item, idx) => ({
      ...item,
      dialogue_order: idx + 1,
    }));
    setLocalDialogues(reordered);
    setIsDirty(true);
    if (selectedDialogueIndex === oldIndex) {
      setSelectedDialogueIndex(newIndex);
    }
  };

  // Nút bấm di chuyển lời thoại Lên / Xuống
  const handleMoveDialogue = (fromIdx: number, toIdx: number) => {
    if (toIdx < 0 || toIdx >= localDialogues.length) return;
    const reordered = arrayMove(localDialogues, fromIdx, toIdx).map((item, idx) => ({
      ...item,
      dialogue_order: idx + 1,
    }));
    setLocalDialogues(reordered);
    setIsDirty(true);
    if (selectedDialogueIndex === fromIdx) {
      setSelectedDialogueIndex(toIdx);
    }
  };

  const activePanel = useMemo(
    () => panels.find((p) => p.id === selectedPanelId),
    [panels, selectedPanelId]
  );

  const activePage = useMemo(() => {
    if (!activePanel) return null;
    return pageMap.get(activePanel.chapter_page_id) || null;
  }, [activePanel, pageMap]);

  const isExtracting =
    extractMutation.isPending ||
    Boolean(activeTaskId && task && task.status !== "error" && task.status !== "completed");

  // Kết quả từng khung gửi kèm tiến độ khi đang OCR cả chapter (bản xem trước, chưa lưu DB)
  const liveResult = isExtracting && task?.result?.live ? task.result : null;
  // Vừa tải lại trang thì chưa biết lần đọc gồm khung nào: lấy từ đầu vào đã lưu của task
  const resumedTask = lastOcrQuery.data?.task_id === activeTaskId ? lastOcrQuery.data : null;
  const liveByPanel = useMemo(() => {
    const map = new Map<number, LivePanelStatus>();
    if (!isExtracting || !activeTaskId) return map;
    const ids: number[] =
      liveResult?.run_panel_ids ??
      (runPanelIds.length > 0
        ? runPanelIds
        : resumedTask
          ? (resumedTask.payload?.panel_ids ?? panels.map((p) => p.id))
          : []);
    for (const id of ids) map.set(id, "waiting");
    for (const p of (liveResult?.panels ?? []) as LivePanelResult[]) map.set(p.panel_id, p);
    // Worker đọc lần lượt theo danh sách: khung đầu tiên chưa có kết quả là khung đang đọc
    const reading = ids.find((id) => map.get(id) === "waiting");
    if (reading !== undefined && task?.status === "processing") map.set(reading, "reading");
    return map;
  }, [isExtracting, activeTaskId, liveResult, runPanelIds, resumedTask, panels, task?.status]);
  const liveStatuses = useMemo(
    () =>
      [...liveByPanel.values()].map((v): UploadStatus => {
        if (v === "reading") return "uploading";
        if (v === "waiting") return "waiting";
        return v.status === "ok" ? "done" : "error";
      }),
    [liveByPanel],
  );
  const selectedLive = activePanel ? liveByPanel.get(activePanel.id) : undefined;
  const previewDialogues: PanelDialogueItem[] =
    typeof selectedLive === "object" && selectedLive.status === "ok" ? (selectedLive.dialogues ?? []) : [];

  // Phím tắt: Ctrl+S lưu khung đang mở, Delete xoá câu đang chọn (Tab / Esc nằm ở ô nhập từng câu)
  const shortcutRef = useRef<(e: KeyboardEvent) => void>(() => undefined);
  shortcutRef.current = (e) => {
    // Tab khác đang mở (antd chỉ ẩn component này), hoặc đang có hộp thoại: không bắt phím
    if (!rootRef.current || rootRef.current.offsetParent === null || !canEdit || selectedLive) return;
    const modalOpen = [...document.querySelectorAll<HTMLElement>(".ant-modal-wrap")].some(
      (el) => el.offsetParent !== null || getComputedStyle(el).display !== "none",
    );
    if (modalOpen) return;

    if ((e.ctrlKey || e.metaKey) && !e.shiftKey && !e.altKey && e.key.toLowerCase() === "s") {
      e.preventDefault(); // không mở hộp "Lưu trang" của trình duyệt
      if (!e.repeat && isDirty && !updateDialoguesMutation.isPending) void handleSaveDialogues();
      return;
    }
    const el = e.target as HTMLElement | null;
    const typing = !!el?.closest?.("input, textarea, select, [contenteditable='true'], .ant-select");
    if (canReshape && e.key === "Delete" && !e.repeat && !typing && selectedDialogueIndex !== null) {
      const removed = localDialogues[selectedDialogueIndex];
      if (!removed) return;
      e.preventDefault();
      handleDeleteDialogueItem(selectedDialogueIndex);
      // Chọn luôn câu kế để xoá tiếp được
      const left = localDialogues.length - 1;
      setSelectedDialogueIndex(left > 0 ? Math.min(selectedDialogueIndex, left - 1) : null);
      message.info({
        content: `Đã xoá câu #${removed.dialogue_order}. Bấm Lưu (Ctrl+S) để ghi lại.`,
        key: "del-dialogue",
      });
    }
  };
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => shortcutRef.current(e);
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, []);

  const dirty = hasPanelOrderChanged || isDirty;
  useEffect(() => onDirtyChange?.(dirty), [dirty, onDirtyChange]);

  return (
    <div ref={rootRef} style={{ display: "flex", flexDirection: "column", gap: 16 }}>
      {loadError && (
        <Alert
          type="error"
          showIcon
          message={`Chưa tải đủ khung tranh và lời thoại. ${errorMessage(loadError)}`}
          action={
            <Button
              onClick={() => {
                void refetchPanels();
                void refetchChapterDialogues();
              }}
            >
              Thử lại
            </Button>
          }
        />
      )}
      {/* 1. Header Toolbar */}
      <Card
        bordered
        style={{
          background: "var(--crt-surface)",
          borderColor: "var(--crt-border)",
          borderRadius: 12,
        }}
        bodyStyle={{ padding: "12px 20px" }}
      >
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 12 }}>
          <div style={{ display: "flex", alignItems: "center", gap: 12 }}>
            <Tag color="blue">{allChapterDialogues.length} câu thoại</Tag>
          </div>

          <Space size="middle">
            <Button
              icon={<BookOutlined />}
              onClick={() => setIsGlossaryModalOpen(true)}
            >
              Từ điển Thuật ngữ (Glossary)
            </Button>

            {canReshape && failedPanels.length > 0 && (
              <Button danger disabled={isExtracting} onClick={handleRetryFailedPanels}>
                Đọc lại {failedPanels.length} khung lỗi
              </Button>
            )}

            {canReshape && (
              <Button
                type="primary"
                icon={<RobotOutlined />}
                loading={isExtracting}
                onClick={() => {
                  if (task?.status === "error") {
                    setActiveTaskId(null);
                  }
                  setIsExtractModalOpen(true);
                }}
                style={{ background: "linear-gradient(135deg, #1890ff 0%, #52c41a 100%)", border: "none" }}
              >
                {task?.status === "error" ? "Thử lại Nhận diện (OCR)" : "Nhận diện Lời thoại (OCR)"}
              </Button>
            )}
          </Space>
        </div>

        {/* Thanh tiến độ WebSocket thời gian thực */}
        {task && activeTaskId && (
          <div
            style={{
              marginTop: 12,
              padding: "10px 14px",
              background: task.status === "error" ? "rgba(255, 77, 79, 0.15)" : "var(--crt-inset)",
              border: task.status === "error" ? "1px solid rgba(255, 77, 79, 0.4)" : "none",
              borderRadius: 8,
            }}
          >
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 6, fontSize: 13 }}>
              <span style={{ fontWeight: 600, color: task.status === "error" ? "var(--crt-red)" : "var(--crt-blue)" }}>
                {task.stage_message || (task.status === "error" ? "Tác vụ gặp lỗi" : "Đang xử lý nhận diện lời thoại...")}
              </span>
              <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                <span style={{ fontWeight: 700, color: task.status === "error" ? "var(--crt-red)" : "inherit" }}>
                  {task.progress}%
                </span>
                {canEdit && (task.status === "pending" || task.status === "processing") && (
                  <Popconfirm
                    title="Huỷ tác vụ nhận diện lời thoại?"
                    description="Lời thoại hiện có được giữ nguyên, kết quả đang quét dở sẽ bị bỏ."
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
                {(task.status === "completed" || task.status === "error") && (
                  <Button
                    size="small"
                    type="text"
                    onClick={() => setActiveTaskId(null)}
                    style={{ color: "var(--crt-text-secondary)", fontSize: 12 }}
                  >
                    Đóng
                  </Button>
                )}
              </div>
            </div>
            <Progress
              percent={task.progress}
              status={task.status === "error" ? "exception" : "active"}
              strokeColor={task.status === "error" ? "#ff4d4f" : { "0%": "#108ee9", "100%": "#87d068" }}
              showInfo={false}
            />
            {liveStatuses.length > 0 && (
              <div style={{ marginTop: 8 }}>
                <UploadStatusSummary statuses={liveStatuses} activeLabel="Đang đọc" />
              </div>
            )}
            {task.status === "error" && task.error_message && (
              <div style={{ marginTop: 6, fontSize: 12, color: "var(--crt-red-soft)", wordBreak: "break-all" }}>
                {task.error_message}
              </div>
            )}
          </div>
        )}
      </Card>

      {/* 2. Bố cục 3 Cột: Phân cấp Cha-Con | Canvas Viewer | Dialogue Editor */}
      <div
        style={{
          display: "grid",
          gridTemplateColumns: "270px 1fr 360px",
          gap: 16,
          height: "calc(100vh - 240px)",
          minHeight: 620,
        }}
      >
        {/* CỘT 1: Phân cấp Cha (Trang) -> Con (Khung tranh) có Kéo thả & Lưu */}
        <div
          style={{
            background: "var(--crt-surface)",
            borderRadius: 12,
            border: "1px solid var(--crt-border)",
            display: "flex",
            flexDirection: "column",
            overflow: "hidden",
          }}
        >
          {/* Header Cột 1 */}
          <div
            style={{
              padding: "10px 14px",
              minHeight: 48,
              boxSizing: "border-box",
              borderBottom: "1px solid var(--crt-border)",
              display: "flex",
              justifyContent: "space-between",
              alignItems: "center",
            }}
          >
            <span style={{ fontWeight: 700, fontSize: 13, color: "var(--crt-text)" }}>
              Khung tranh ({panels.length})
            </span>

            {canReshape && hasPanelOrderChanged ? (
              <Space size={4}>
                <Button size="small" onClick={handleResetPanelOrder}>
                  Huỷ
                </Button>
                <Button
                  size="small"
                  type="primary"
                  loading={reorderPanelsMutation.isPending}
                  onClick={handleSavePanelOrder}
                  style={{ background: "var(--crt-green)", borderColor: "var(--crt-green)", fontWeight: 600 }}
                >
                  Lưu thứ tự
                </Button>
              </Space>
            ) : (
              <ReloadOutlined
                style={{ cursor: "pointer", opacity: 0.7 }}
                onClick={() => refetchPanels()}
                title="Làm mới danh sách"
              />
            )}
          </div>

          {/* Body Cột 1: Danh sách nhóm Cha (Trang) -> Con (Khung tranh) */}
          <div style={{ flex: 1, overflowY: "auto", padding: "10px 8px" }}>
            {panelsQuery.isLoading ? (
              <ListSkeleton rows={8} />
            ) : localGroups.length === 0 ? (
              <div style={{ textAlign: "center", padding: "40px 10px", color: "var(--crt-muted)" }}>
                Chưa có khung tranh nào
              </div>
            ) : (
              localGroups.map(({ page, panels: pagePanels }) => (
                <div key={page.id} style={{ marginBottom: 14 }}>
                  {/* CẤP CHA: Trang */}
                  <div
                    style={{
                      display: "flex",
                      alignItems: "center",
                      justifyContent: "space-between",
                      padding: "6px 10px",
                      background: "rgba(var(--crt-tint), 0.05)",
                      borderRadius: 6,
                      marginBottom: 8,
                      borderLeft: "3px solid var(--crt-blue)",
                    }}
                  >
                    <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                      <FileImageOutlined style={{ color: "var(--crt-blue)", fontSize: 13 }} />
                      <span style={{ fontWeight: 700, fontSize: 12, color: "var(--crt-text)" }}>
                        Trang {page.page_number}
                      </span>
                    </div>
                    <Space size={6}>
                      <Tag color="blue" style={{ margin: 0, fontSize: 10, padding: "0 6px" }}>
                        {pagePanels.length} khung
                      </Tag>
                      {canReshape && (
                        <Tooltip title={`Quét lại nhận diện OCR cho toàn bộ Trang ${page.page_number}`}>
                          <Button
                            size="small"
                            type="text"
                            icon={<ReloadOutlined spin={rescanningPageId === page.id} />}
                            loading={rescanningPageId === page.id}
                            onClick={(e) => {
                              e.stopPropagation();
                              handleRescanPage(page.id, page.page_number);
                            }}
                            style={{
                              padding: "0 4px",
                              height: 22,
                              fontSize: 11,
                              color: "var(--crt-blue)",
                              display: "inline-flex",
                              alignItems: "center",
                              gap: 2,
                            }}
                          >
                            Quét lại
                          </Button>
                        </Tooltip>
                      )}
                    </Space>
                  </div>

                  {/* CẤP CON: Các khung tranh trong trang (Có kéo thả & nút Lên/Xuống) */}
                  <div style={{ paddingLeft: 8 }}>
                    <DndContext
                      id={`dnd-page-${page.id}`}
                      sensors={sensors}
                      collisionDetection={closestCenter}
                      onDragEnd={(e) => handleDragEndPanels(e, page.id)}
                    >
                      <SortableContext
                        items={pagePanels.map((p) => p.id)}
                        strategy={verticalListSortingStrategy}
                      >
                        {pagePanels.map((panel, idx) => (
                          <SortableDialoguePanelItem
                            key={panel.id}
                            panel={panel}
                            pageNumber={page.page_number}
                            isSelected={panel.id === selectedPanelId}
                            dialogueCount={dialogueCountByPanel.get(panel.id) || 0}
                            chapterId={chapter.id}
                            canEdit={canReshape}
                            index={idx}
                            totalInPage={pagePanels.length}
                            onSelect={() => void handleSelectPanel(panel.id)}
                            onMoveUp={() => handleMovePanel(page.id, idx, idx - 1)}
                            onMoveDown={() => handleMovePanel(page.id, idx, idx + 1)}
                            onRescanPanel={() => handleRescanPanel(panel.id, panel.panel_index_in_page)}
                            isRescanning={rescanningPanelId === panel.id || rescanningPageId === page.id}
                            onDeletePanel={() => handleDeletePanel(panel.id, panel.panel_index_in_page)}
                            liveStatus={liveByPanel.get(panel.id)}
                          />
                        ))}
                      </SortableContext>
                    </DndContext>
                  </div>
                </div>
              ))
            )}
          </div>
        </div>

        {/* CỘT 2: Panel Viewer Canvas */}
        <div style={{ height: "100%", overflow: "hidden" }}>
          {activePanel ? (
            <DialogueCanvasViewer
              imageUrl={activePanel.image_url ?? ""}
              imageWidth={activePanel.bbox_width}
              imageHeight={activePanel.bbox_height}
              dialogues={selectedLive ? previewDialogues : localDialogues}
              selectedIndex={selectedDialogueIndex}
              highlightIndex={hoveredDialogueIndex}
              onSelectIndex={handleSelectFromCanvas}
              onAddDialogue={handleAddBox}
              onUpdateDialogue={handleUpdateDialogueItem}
              onDeleteDialogue={handleDeleteDialogueItem}
              canEdit={canReshape && !selectedLive}
              onRescanPanel={() => handleRescanPanel(activePanel.id, activePanel.panel_index_in_page)}
              isRescanningPanel={activePanel ? rescanningPanelId === activePanel.id : false}
              onRescanPage={activePage ? () => handleRescanPage(activePage.id, activePage.page_number) : undefined}
              isRescanningPage={activePage ? rescanningPageId === activePage.id : false}
              pageNumber={activePage?.page_number}
              onOcrSelectedBox={handleRunOcrForBox}
              isOcrRunning={ocrRunningIndex !== null}
              autoOcrOnDraw={autoOcrOnDraw}
              onToggleAutoOcr={setAutoOcrOnDraw}
            />
          ) : (
            <div
              style={{
                height: "100%",
                display: "flex",
                alignItems: "center",
                justifyContent: "center",
                background: "var(--crt-surface)",
                borderRadius: 12,
                border: "1px solid var(--crt-border)",
              }}
            >
              {panelsQuery.isLoading ? (
                <Spin />
              ) : (
                <Empty description="Chọn một khung tranh bên trái để xem" />
              )}
            </div>
          )}
        </div>

        {/* CỘT 3: Danh sách Lời thoại (Dialogue Editor) */}
        {selectedLive ? (
          // Đang OCR cả chapter: xem câu vừa đọc của khung (chỉ xem, chưa lưu)
          <DialogueLivePreview
            title={
              activePage
                ? `Trang ${activePage.page_number} · Khung #${activePanel?.panel_index_in_page}`
                : "Khung đang chọn"
            }
            live={typeof selectedLive === "object" ? selectedLive : null}
            reading={selectedLive === "reading"}
          />
        ) : (
        <div
          style={{
            background: "var(--crt-surface)",
            borderRadius: 12,
            border: "1px solid var(--crt-border)",
            display: "flex",
            flexDirection: "column",
            overflow: "hidden",
          }}
        >
          {/* Header Cột 3 */}
          <div
            style={{
              padding: "10px 14px",
              boxSizing: "border-box",
              borderBottom: "1px solid var(--crt-border)",
              display: "flex",
              flexDirection: "column",
              gap: 8,
            }}
          >
            {/* Dòng 1: Tiêu đề Trang · Khung & Huy hiệu Số câu */}
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
              <span
                style={{
                  fontWeight: 700,
                  fontSize: 13,
                  color: "var(--crt-text)",
                  whiteSpace: "nowrap",
                  overflow: "hidden",
                  textOverflow: "ellipsis",
                }}
                title={
                  activePage
                    ? `Trang ${activePage.page_number} · Khung #${activePanel?.panel_index_in_page}`
                    : "Chưa chọn khung"
                }
              >
                {activePage
                  ? `Trang ${activePage.page_number} · Khung #${activePanel?.panel_index_in_page}`
                  : "Chưa chọn khung"}
              </span>
              <Tag
                color={localDialogues.length > 0 ? "blue" : "default"}
                style={{ margin: 0, fontSize: 11, padding: "0 6px", flexShrink: 0 }}
              >
                {localDialogues.length} câu
              </Tag>
            </div>

            {/* Dòng 2: Các nút thao tác Quét lại chữ & Lưu vị trí & thoại */}
            {canEdit && (
              <div style={{ display: "flex", justifyContent: "flex-end", alignItems: "center", gap: 6 }}>
                {canReshape && activePanel && (
                  <Tooltip title={`Chỉ quét lại bong bóng thoại & nhận diện chữ trong Khung #${activePanel.panel_index_in_page}`}>
                    <Button
                      size="small"
                      icon={<ReloadOutlined spin={activePanel ? rescanningPanelId === activePanel.id : false} />}
                      loading={activePanel ? rescanningPanelId === activePanel.id : false}
                      onClick={() => handleRescanPanel(activePanel.id, activePanel.panel_index_in_page)}
                    >
                      Quét lại chữ
                    </Button>
                  </Tooltip>
                )}
                <Tooltip title={isDirty ? "Lưu vị trí bong bóng và nội dung lời thoại (Ctrl+S)" : "Chưa có thay đổi nào cần lưu"}>
                  <Button
                    type="primary"
                    size="small"
                    icon={<SaveOutlined />}
                    loading={updateDialoguesMutation.isPending}
                    disabled={!isDirty}
                    onClick={handleSaveDialogues}
                    style={
                      isDirty
                        ? { background: "var(--crt-green)", borderColor: "var(--crt-green)", fontWeight: 600 }
                        : undefined
                    }
                  >
                    Lưu vị trí & thoại
                  </Button>
                </Tooltip>
              </div>
            )}
          </div>

          {/* Body Cột 3: Danh sách các câu thoại */}
          <div
            ref={dialogueListRef}
            style={{ flex: 1, overflowY: "auto", padding: 12, display: "flex", flexDirection: "column", gap: 12 }}
          >
            {panelsQuery.isLoading || dialoguesQuery.isLoading ? (
              <ListSkeleton rows={4} height={120} />
            ) : localDialogues.length === 0 ? (
              <div style={{ padding: "40px 0", textAlign: "center" }}>
                <Empty
                  description={
                    <span>
                      Chưa có lời thoại nào.
                      <br />
                      Bấm nút <b>"Vẽ thêm bong bóng"</b> hoặc chạy <b>"Nhận diện Lời thoại (OCR)"</b>.
                    </span>
                  }
                />
              </div>
            ) : (
              <DndContext
                id="dnd-dialogues"
                sensors={sensors}
                collisionDetection={closestCenter}
                onDragEnd={handleDragEndDialogues}
              >
                <SortableContext
                  items={localDialogues.map((d, idx) => (d.id ? `dlg-${d.id}` : `local-${idx}`))}
                  strategy={verticalListSortingStrategy}
                >
                  {localDialogues.map((dlg, index) => (
                    <SortableDialogueCard
                      key={dlg.id ? `dlg-${dlg.id}` : `local-${index}`}
                      dialogue={dlg}
                      index={index}
                      total={localDialogues.length}
                      isSelected={selectedDialogueIndex === index}
                      canEdit={canEdit}
                      canDelete={canReshape}
                      kindOptions={KIND_OPTIONS}
                      onSelect={() => setSelectedDialogueIndex(index)}
                      onHover={(on) => setHoveredDialogueIndex(on ? index : null)}
                      onTab={(step) => {
                        const next = dialogueInput(index + step);
                        next?.focus();
                        return !!next;
                      }}
                      onUpdate={(patch) => handleUpdateDialogueItem(index, patch)}
                      onDelete={() => handleDeleteDialogueItem(index)}
                      onMoveUp={() => handleMoveDialogue(index, index - 1)}
                      onMoveDown={() => handleMoveDialogue(index, index + 1)}
                      onRunOcr={() => handleRunOcrForBox(index)}
                      isOcrRunning={ocrRunningIndex === index}
                    />
                  ))}
                </SortableContext>
              </DndContext>
            )}

            {canReshape && activePanel && (
              <Button
                type="dashed"
                icon={<PlusOutlined />}
                onClick={() =>
                  handleAddBox({
                    bbox_x: 20,
                    bbox_y: 20,
                    bbox_width: 80,
                    bbox_height: 50,
                  })
                }
                style={{ marginTop: 4 }}
              >
                Thêm câu thoại thủ công
              </Button>
            )}
          </div>
          {canEdit && localDialogues.length > 0 && (
            <div
              style={{
                padding: "8px 14px",
                borderTop: "1px solid var(--crt-border)",
                fontSize: 11,
                color: "var(--crt-muted)",
              }}
            >
              <b>Tab</b> câu kế · <b>Ctrl+S</b> lưu
              {canReshape && (
                <>
                  {" "}· <b>Esc</b> rời ô chữ, rồi <b>Delete</b> xoá câu
                </>
              )}
            </div>
          )}
        </div>
        )}
      </div>

      {/* 3. Modal cấu hình nhận diện OCR */}
      <Modal
        open={isExtractModalOpen}
        onCancel={() => setIsExtractModalOpen(false)}
        onOk={handleStartExtraction}
        confirmLoading={extractMutation.isPending}
        okText="Bắt đầu nhận diện"
        cancelText="Hủy"
        title={
          <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <RobotOutlined style={{ color: "var(--crt-blue)" }} />
            <span>Cấu hình Nhận diện Lời thoại & OCR</span>
          </div>
        }
      >
        <div style={{ display: "flex", flexDirection: "column", gap: 16, padding: "12px 0" }}>
          {allChapterDialogues.length === 0 && (
            <Alert
              type={uncutPages > 0 ? "warning" : "info"}
              showIcon
              message="Sang bước đọc thoại thì không cắt hay sửa khung được nữa"
              description={
                uncutPages > 0
                  ? `Còn ${uncutPages} trang cắt lỗi hoặc chưa có khung. Hãy xử lý các trang đó trước.`
                  : "Hãy kiểm tra kỹ các khung ở bước 1 trước khi bắt đầu."
              }
            />
          )}
          {allChapterDialogues.length > 0 && (
            <Alert
              type="warning"
              showIcon
              message={`Chapter đã có ${allChapterDialogues.length} câu thoại`}
              description="Nhận diện lại toàn chapter sẽ ghi đè toàn bộ câu thoại hiện có, kể cả phần đã sửa tay. Muốn làm lại một phần, hãy dùng nút quét lại từng trang / từng khung."
            />
          )}
          <div>
            <label style={{ display: "block", fontWeight: 600, marginBottom: 6 }}>
              Bộ máy OCR (OCR Engine):
            </label>
            <Radio.Group
              value={ocrEngine}
              onChange={(e) => setOcrEngine(e.target.value)}
              style={{ display: "flex", flexDirection: "column", gap: 8 }}
            >
              <Radio value="auto">
                <b>Tự động (Khuyên dùng):</b> VietOCR cho tiếng Việt/Anh, Tesseract cho ngôn ngữ khác
              </Radio>
              <Radio value="vietocr">
                <b>VietOCR:</b> Chuyên tiếng Việt có dấu, chạy GPU
              </Radio>
              <Radio value="tesseract">
                <b>Tesseract:</b> Dự phòng, độ chính xác thấp với chữ truyện tranh
              </Radio>
            </Radio.Group>
          </div>

          <div>
            <label style={{ display: "block", fontWeight: 600, marginBottom: 6 }}>
              Tùy chọn nâng cao:
            </label>
            <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
              <Checkbox
                checked={applyGlossary}
                onChange={(e) => setApplyGlossary(e.target.checked)}
              >
                Áp dụng <b>Từ điển Thuật ngữ (Glossary)</b> để tự sửa tên riêng/chiêu thức
              </Checkbox>
              <Checkbox
                checked={detectSfx}
                onChange={(e) => setDetectSfx(e.target.checked)}
              >
                Nhận diện cả <b>Chữ hiệu ứng âm thanh (SFX)</b> vẽ tay
              </Checkbox>
            </div>
          </div>
        </div>
      </Modal>

      {/* 4. Modal Quản lý từ điển Glossary */}
      <DialogueGlossaryModal
        open={isGlossaryModalOpen}
        onClose={() => setIsGlossaryModalOpen(false)}
        projectId={chapter.project_id}
        canEdit={canEdit}
      />
    </div>
  );
};
