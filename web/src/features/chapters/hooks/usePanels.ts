import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";

import { getAccessToken } from "../../../shared/features/auth";
import { isClientError } from "../../../shared/lib/http";
import { chapterApi } from "../api/chapterApi";
import type { PagePanelItem, PipelineTask } from "../types";
import { MEDIA_URL_REFRESH_MS } from "./useChapters";

export function useChapterPanels(chapterId: number) {
  return useQuery({
    queryKey: ["chapters", chapterId, "panels"],
    queryFn: () => chapterApi.listPanels(chapterId),
    enabled: Boolean(chapterId),
    refetchInterval: MEDIA_URL_REFRESH_MS,
  });
}

export function usePagePanels(pageId: number | null) {
  return useQuery({
    queryKey: ["chapter-pages", pageId, "panels"],
    queryFn: () => (pageId ? chapterApi.listPagePanels(pageId) : Promise.resolve([])),
    enabled: Boolean(pageId),
    refetchInterval: MEDIA_URL_REFRESH_MS,
  });
}

export function useTriggerExtractPanels(chapterId: number) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (pageIds?: number[]) => chapterApi.triggerExtractPanels(chapterId, pageIds),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["chapters", chapterId] });
      queryClient.invalidateQueries({ queryKey: ["chapters", chapterId, "panels"] });
    },
  });
}

export function useExtractPagePanels(chapterId: number, pageId: number | null) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: () => chapterApi.extractPagePanels(chapterId, pageId!),
    // Lời thoại của khung cũ bị xoá theo. Quá giờ / mất mạng thì Main vẫn có thể đã làm xong
    onSettled: () => {
      queryClient.invalidateQueries({ queryKey: ["chapters", chapterId, "dialogues"] });
      queryClient.invalidateQueries({ queryKey: ["chapter-pages", pageId, "panels"] });
      queryClient.invalidateQueries({ queryKey: ["chapters", chapterId, "panels"] });
    },
  });
}

export function useUpdatePagePanels(pageId: number, chapterId: number) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (panels: PagePanelItem[]) => chapterApi.updatePagePanels(pageId, panels),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["chapters", chapterId, "dialogues"] });
      queryClient.invalidateQueries({ queryKey: ["chapter-pages", pageId, "panels"] });
      queryClient.invalidateQueries({ queryKey: ["chapters", chapterId, "panels"] });
    },
  });
}

export function useReorderPanels(chapterId: number) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (panelIds: number[]) => chapterApi.reorderPanels(chapterId, panelIds),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["chapter-pages"] });
      queryClient.invalidateQueries({ queryKey: ["chapters", chapterId, "panels"] });
    },
  });
}

export function useDeletePanel(chapterId: number) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (panelId: number) => chapterApi.deletePanel(chapterId, panelId),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["chapter-pages"] });
      queryClient.invalidateQueries({ queryKey: ["chapters", chapterId, "panels"] });
      queryClient.invalidateQueries({ queryKey: ["chapters", chapterId, "dialogues"] });
    },
  });
}

const FAILED_STATUSES = new Set(["error", "failed", "cancelled"]);

/**
 * Theo dõi tiến độ 1 task: WebSocket thời gian thực + polling dự phòng.
 * onCompleted / onFailed được gọi đúng 1 lần cho mỗi task (dù cả 2 kênh cùng báo).
 */
export function useTaskProgress(
  taskId: string | null,
  onCompleted?: (task: PipelineTask) => void,
  onFailed?: (message: string) => void,
) {
  const [task, setTask] = useState<PipelineTask | null>(null);
  // WebSocket đang mở thì không cần polling (tránh mỗi 2 giây 1 truy vấn DB thừa)
  const [wsOpen, setWsOpen] = useState(false);
  const onCompletedRef = useRef(onCompleted);
  const onFailedRef = useRef(onFailed);
  const finishedTaskRef = useRef<string | null>(null);

  useEffect(() => {
    onCompletedRef.current = onCompleted;
    onFailedRef.current = onFailed;
  }, [onCompleted, onFailed]);

  const isFinished = task?.status === "completed" || FAILED_STATUSES.has(task?.status ?? "");

  const handleStatus = (
    status: string | undefined,
    errorMessage?: string | null,
    data?: Partial<PipelineTask>,
  ) => {
    if (!taskId || finishedTaskRef.current === taskId) return;
    if (status === "completed") {
      finishedTaskRef.current = taskId;
      onCompletedRef.current?.({ ...(data as PipelineTask), task_id: taskId });
    } else if (status && FAILED_STATUSES.has(status)) {
      finishedTaskRef.current = taskId;
      onFailedRef.current?.(errorMessage || "Tác vụ thất bại");
    }
  };

  // 1. Polling dự phòng (khi WebSocket không kết nối được)
  const query = useQuery({
    queryKey: ["tasks", taskId],
    queryFn: () => (taskId ? chapterApi.getTask(taskId) : null),
    enabled: Boolean(taskId) && !isFinished,
    // Lỗi 4xx (bị xoá khỏi dự án, task / chapter không còn): dừng hỏi, không lặp vô hạn
    refetchInterval: (q) => (wsOpen || isClientError(q.state.error) ? false : 2000),
  });
  const refetchTaskRef = useRef(query.refetch);
  refetchTaskRef.current = query.refetch;

  useEffect(() => {
    if (query.data) {
      setTask(query.data);
      handleStatus(query.data.status, query.data.error_message, query.data);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [query.data]);

  // Không còn xem được task (mất quyền / task, chapter đã bị xoá): kết thúc theo dõi và báo rõ lý do
  // thay vì để thanh tiến độ treo mãi ở "đang xử lý".
  useEffect(() => {
    const error = query.error;
    if (!taskId || !isClientError(error)) return;
    const message =
      error.status === 403 || error.status === 404
        ? "Không còn theo dõi được tác vụ: bạn không còn quyền truy cập, hoặc tác vụ / chapter đã bị xoá."
        : error.message;
    setTask((prev) => (prev ? { ...prev, status: "error", error_message: message } : prev));
    handleStatus("error", message);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [query.error, taskId]);

  // 2. WebSocket thời gian thực (token qua query string vì trình duyệt không gửi được header)
  useEffect(() => {
    if (!taskId) {
      setTask(null);
      setWsOpen(false);
      return;
    }
    // Chuyển thẳng sang task khác: bỏ trạng thái "đã xong / lỗi" của task cũ, nếu không polling
    // dự phòng của task mới sẽ bị tắt
    setTask((prev) => (prev && prev.task_id !== taskId ? null : prev));

    const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
    const token = getAccessToken();
    const wsUrl = `${protocol}//${window.location.host}/api/v1/ws/tasks/${taskId}${
      token ? `?token=${encodeURIComponent(token)}` : ""
    }`;

    let ws: WebSocket | null = null;
    try {
      ws = new WebSocket(wsUrl);
      ws.onopen = () => {
        setWsOpen(true);
        // Task có thể đã xong trước khi WebSocket kịp đăng ký: hỏi trạng thái 1 lần
        void refetchTaskRef.current();
      };
      ws.onclose = () => setWsOpen(false);
      ws.onerror = () => setWsOpen(false);
      ws.onmessage = (event) => {
        try {
          const data = JSON.parse(event.data);
          setTask((prev) => ({
            ...(prev || {
              id: 0,
              task_id: taskId,
              project_id: 0,
              chapter_id: null,
              task_type: "",
              queue_name: "",
              status: "processing",
              progress: 0,
            }),
            progress: data.progress ?? prev?.progress ?? 0,
            stage_message: data.stage_message ?? prev?.stage_message,
            status: data.status ?? prev?.status ?? "processing",
            error_message: data.error_message,
            result: data.result,
          }));
          handleStatus(data.status, data.error_message, data);
        } catch {
          // bỏ qua message không phải JSON
        }
      };
    } catch {
      // Không mở được WebSocket -> polling vẫn chạy
    }

    return () => {
      if (ws) {
        ws.onclose = null;
        ws.close();
      }
      setWsOpen(false);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [taskId]);

  return task;
}

/** Task gần nhất của chapter theo loại: báo lỗi lần trước + theo dõi tiếp task đang chạy
 * sau khi tải lại trang (task chạy ngầm trên worker, không phụ thuộc trình duyệt). */
export function useLastChapterTask(chapterId: number, taskType: string) {
  return useQuery({
    queryKey: ["chapters", chapterId, "tasks", taskType],
    queryFn: async () => {
      const tasks = await chapterApi.listChapterTasks(chapterId, taskType);
      return tasks[0] ?? null;
    },
    enabled: !!chapterId,
    refetchOnMount: "always",
  });
}

/** Lần cắt khung cả chapter gần nhất. */
export function useLastExtractTask(chapterId: number) {
  return useLastChapterTask(chapterId, "ai.extract_panels");
}

/**
 * Mở lại tab (tải lại trang / chuyển tab) khi task vẫn đang chạy: theo dõi tiếp task đó.
 * Chỉ tự nối lại 1 lần mỗi lần mở, không giành lại task người dùng đã đóng.
 */
export function useResumeRunningTask(
  lastTaskQuery: { data?: PipelineTask | null; isFetchedAfterMount: boolean },
  activeTaskId: string | null,
  setActiveTaskId: (id: string) => void,
) {
  const resumedRef = useRef(false);
  // Chỉ dùng dữ liệu vừa hỏi lại server (cache cũ có thể còn "processing" của task đã xong)
  const lastTask = lastTaskQuery.isFetchedAfterMount ? lastTaskQuery.data : undefined;
  useEffect(() => {
    if (resumedRef.current || lastTask === undefined) return;
    resumedRef.current = true;
    if (!lastTask) return;
    if (!activeTaskId && (lastTask.status === "pending" || lastTask.status === "processing")) {
      setActiveTaskId(lastTask.task_id);
    }
  }, [lastTask, activeTaskId, setActiveTaskId]);

  // Task bị kẹt được hệ thống (BT-04) tự chạy lại dưới mã mới: chuyển sang theo dõi task mới
  const followedRetryRef = useRef<string | null>(null);
  useEffect(() => {
    if (!lastTask?.retry_of || followedRetryRef.current === lastTask.task_id) return;
    if (lastTask.status !== "pending" && lastTask.status !== "processing") return;
    followedRetryRef.current = lastTask.task_id;
    setActiveTaskId(lastTask.task_id);
  }, [lastTask, setActiveTaskId]);
}
