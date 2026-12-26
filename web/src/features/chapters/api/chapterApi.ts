import {
  ApiError,
  http,
  NETWORK_ERROR_MESSAGE,
  NetworkError,
  recoverFromUnauthorized,
  TIMEOUT_MESSAGE,
  UPLOAD_TIMEOUT_MS,
} from "@crt/shared";
import { getAccessToken } from "../../../shared/features/auth";

import type {
  Chapter,
  ChapterCreatePayload,
  ChapterListResponse,
  ChapterPage,
  ChapterPanel,
  ChapterUpdatePayload,
  DialogueExtractOptions,
  PagePanelItem,
  PanelDialogue,
  PanelDialogueItem,
  PipelineTask,
  ProjectGlossary,
} from "../types";

/**
 * Main chờ worker rồi mới trả lời (cắt / quét lại 1 trang, 1 khung, 1 vùng; lưu khung kèm cắt ảnh):
 * mỗi bước tối đa 65 giây, quét lại 1 trang có 2 bước. Chờ ngắn hơn sẽ báo "quá giờ" dù Main vẫn
 * đang làm và sẽ lưu kết quả.
 */
const WORKER_WAIT = { timeoutMs: 150_000 };

/** Mỗi lượt upload tối đa 8 trang (Main đẩy song song 8 ảnh lên Drive) và 40 MB. */
export const UPLOAD_BATCH_MAX_FILES = 8;
export const UPLOAD_BATCH_MAX_BYTES = 40 * 1024 * 1024;

export interface UploadBatchProgress {
  /** Số trang Main đã lưu xong lên Google Drive */
  savedPages: number;
  totalPages: number;
  /** Số byte trình duyệt đã gửi tới Main */
  sentBytes: number;
  totalBytes: number;
  batchIndex: number;
  batchCount: number;
  /** sending: đang gửi lượt hiện tại; saving: Main đang lưu lượt này lên Drive; done: xong hết */
  phase: "sending" | "saving" | "done";
  percent: number;
}

/** Dòng trạng thái hiển thị dưới thanh tiến độ upload. */
export function uploadProgressText(p: UploadBatchProgress): string {
  if (p.phase === "done") return `Đã lưu ${p.totalPages}/${p.totalPages} trang lên Google Drive`;
  const step = p.batchCount > 1 ? ` (lượt ${p.batchIndex + 1}/${p.batchCount})` : "";
  const doing =
    p.phase === "sending" ? "Đang gửi ảnh tới máy chủ" : "Máy chủ đang lưu lên Google Drive";
  return `${doing}${step}. Đã lưu ${p.savedPages}/${p.totalPages} trang`;
}

const fileNameCollator =new Intl.Collator(undefined, { numeric: true, sensitivity: "base" });

/** Sắp tự nhiên theo tên file (1.jpg, 2.jpg, 10.jpg), giống cách Main sắp. */
export function sortFilesByName(files: File[]): File[] {
  return [...files].sort((a, b) => fileNameCollator.compare(a.name, b.name));
}

function splitIntoBatches(files: File[]): File[][] {
  const batches: File[][] = [];
  let current: File[] = [];
  let currentBytes = 0;
  for (const file of files) {
    const full =
      current.length >= UPLOAD_BATCH_MAX_FILES ||
      (current.length > 0 && currentBytes + file.size > UPLOAD_BATCH_MAX_BYTES);
    if (full) {
      batches.push(current);
      current = [];
      currentBytes = 0;
    }
    current.push(file);
    currentBytes += file.size;
  }
  if (current.length) batches.push(current);
  return batches;
}

export const chapterApi = {
  list: (
    projectId: number,
    params?: { status?: string; page?: number; page_size?: number },
  ) =>
    http.get<ChapterListResponse>(`/v1/projects/${projectId}/chapters`, {
      status: params?.status,
      page: params?.page,
      page_size: params?.page_size,
    }),

  create: (projectId: number, payload: ChapterCreatePayload) =>
    http.post<Chapter>(`/v1/projects/${projectId}/chapters`, payload),

  get: (chapterId: number) => http.get<Chapter>(`/v1/chapters/${chapterId}`),

  update: (chapterId: number, payload: ChapterUpdatePayload) =>
    http.patch<Chapter>(`/v1/chapters/${chapterId}`, payload),

  delete: (chapterId: number) => http.delete<void>(`/v1/chapters/${chapterId}`),

  uploadImages: (chapterId: number, files: File[]) => {
    const formData = new FormData();
    for (const file of files) {
      formData.append("files", file);
    }
    return http.post<ChapterPage[]>(`/v1/chapters/${chapterId}/upload-images`, formData);
  },

  /**
   * Gửi 1 lượt ảnh (1 request). `onProgress` báo số byte trình duyệt đã gửi tới Main; phần
   * Main đẩy lên Google Drive không đo được ở đây (xem uploadImagesInBatches).
   * keepOrder: Main giữ đúng thứ tự gửi thay vì tự sắp theo tên file.
   */
  uploadImagesWithProgress: (
    chapterId: number,
    files: File[],
    onProgress?: (loaded: number, total: number, percent: number) => void,
    signal?: AbortSignal,
    keepOrder = false,
  ): Promise<ChapterPage[]> => {
    return new Promise((resolve, reject) => {
      if (signal?.aborted) {
        reject(new DOMException("Upload bị hủy bởi người dùng", "AbortError"));
        return;
      }
      const formData = new FormData();
      for (const file of files) {
        formData.append("files", file);
      }
      formData.append("keep_order", keepOrder ? "true" : "false");

      const xhr = new XMLHttpRequest();
      xhr.open("POST", `/api/v1/chapters/${chapterId}/upload-images`);

      const token = getAccessToken();
      if (token) {
        xhr.setRequestHeader("Authorization", `Bearer ${token}`);
      }

      if (onProgress) {
        xhr.upload.onprogress = (event) => {
          if (event.lengthComputable) {
            const percent = Math.min(99, Math.round((event.loaded / event.total) * 100));
            onProgress(event.loaded, event.total, percent);
          }
        };
      }

      if (signal) {
        const onAbort = () => {
          xhr.abort();
          reject(new DOMException("Upload bị hủy bởi người dùng", "AbortError"));
        };
        signal.addEventListener("abort", onAbort);
        xhr.onloadend = () => signal.removeEventListener("abort", onAbort);
      }

      xhr.onload = () => {
        if (xhr.status >= 200 && xhr.status < 300) {
          try {
            const data = JSON.parse(xhr.responseText) as ChapterPage[];
            if (onProgress) onProgress(1, 1, 100);
            resolve(data);
          } catch {
            reject(new Error("Lỗi đọc dữ liệu phản hồi từ máy chủ"));
          }
        } else {
          // Cùng kiểu lỗi với các API khác (ApiError có status + code) để giao diện xử lý chung
          let body: { error?: { code?: string; message?: string; details?: Record<string, unknown> } } = {};
          try {
            body = JSON.parse(xhr.responseText);
          } catch {
            // không phải JSON (lỗi proxy...)
          }
          reject(
            new ApiError(
              xhr.status,
              body.error?.code ?? "http_error",
              body.error?.message ?? `Lỗi tải ảnh lên máy chủ (${xhr.status})`,
              body.error?.details ?? {},
            ),
          );
        }
      };

      // Mất mạng giữa chừng: Main tự dọn ảnh đã nhận dở, chỉ cần tải lên lại
      xhr.onerror = () => {
        reject(new NetworkError("network_error", `${NETWORK_ERROR_MESSAGE} Ảnh chưa được lưu, hãy tải lên lại.`));
      };
      xhr.timeout = UPLOAD_TIMEOUT_MS;
      xhr.ontimeout = () => {
        reject(new NetworkError("timeout", TIMEOUT_MESSAGE));
      };

      xhr.send(formData);
    });
  },

  /**
   * Tải 1 chapter lên thành NHIỀU LƯỢT NHỎ (mỗi lượt <= UPLOAD_BATCH_MAX_FILES trang /
   * UPLOAD_BATCH_MAX_BYTES), lần lượt từng lượt. Mỗi lượt Main lưu xong lên Google Drive mới
   * trả lời, nên tiến độ "Đã lưu X/N trang" là thật (tính cả chặng lên Drive). Lỗi giữa chừng:
   * các lượt trước đã lưu vẫn giữ, báo lỗi `upload_partial` kèm số trang đã lưu; KHÔNG tự gửi
   * lại (Main có thể đã lưu xong mà trình duyệt không nhận được trả lời -> trùng trang).
   *
   * order: "name" = sắp tự nhiên theo tên file (1, 2, 10); "as_given" = giữ thứ tự truyền vào
   * (người dùng đã kéo thả sắp xếp).
   */
  uploadImagesInBatches: async (
    chapterId: number,
    files: File[],
    options: {
      order?: "name" | "as_given";
      onProgress?: (progress: UploadBatchProgress) => void;
      signal?: AbortSignal;
    } = {},
  ): Promise<ChapterPage[]> => {
    const ordered = options.order === "as_given" ? [...files] : sortFilesByName(files);
    const batches = splitIntoBatches(ordered);
    const totalPages = ordered.length;
    const totalBytes = ordered.reduce((sum, f) => sum + f.size, 0);
    let savedPages = 0;
    let savedBytes = 0;
    let pages: ChapterPage[] = [];

    const report = (batchIndex: number, batchSent: number, phase: UploadBatchProgress["phase"]) => {
      if (!options.onProgress) return;
      const batch = batches[batchIndex] ?? [];
      const batchBytes = batch.reduce((sum, f) => sum + f.size, 0) || 1;
      // Trong 1 lượt: gửi tới Main ~30%, Main lưu lên Drive ~70% (chặng lâu nhất).
      const inBatch = phase === "sending" ? 0.3 * Math.min(1, batchSent / batchBytes) : 0.3;
      const raw = ((savedPages + batch.length * inBatch) / Math.max(totalPages, 1)) * 100;
      options.onProgress({
        savedPages,
        totalPages,
        sentBytes: savedBytes + batchSent,
        totalBytes,
        batchIndex,
        batchCount: batches.length,
        phase,
        percent: Math.min(99, Math.round(raw)),
      });
    };

    for (let i = 0; i < batches.length; i++) {
      const batch = batches[i];
      const batchBytes = batch.reduce((sum, f) => sum + f.size, 0);
      const sendBatch = () => {
        report(i, 0, "sending");
        return chapterApi.uploadImagesWithProgress(
          chapterId,
          batch,
          (loaded, _total, percent) => {
            if (percent >= 100) return; // lượt đã xong: vòng lặp tự báo tiếp
            report(i, loaded, loaded >= batchBytes ? "saving" : "sending");
          },
          options.signal,
          true, // đã sắp xếp ở trình duyệt: Main giữ nguyên thứ tự gửi
        );
      };
      try {
        try {
          pages = await sendBatch();
        } catch (err) {
          // Access token hết hạn giữa chừng (15 phút). 401 nghĩa là Main chưa lưu gì của lượt này
          // nên làm mới token rồi gửi lại 1 lần là an toàn.
          if (!(err instanceof ApiError) || err.status !== 401) throw err;
          if (!(await recoverFromUnauthorized(err))) throw err;
          pages = await sendBatch();
        }
      } catch (err) {
        if (savedPages === 0 || (err as { name?: string })?.name === "AbortError") throw err;
        const reason =
          err instanceof ApiError || err instanceof NetworkError ? err.message : String(err);
        throw new ApiError(
          err instanceof ApiError ? err.status : 0,
          "upload_partial",
          `Đã lưu ${savedPages}/${totalPages} trang. ${totalPages - savedPages} trang còn lại chưa lưu: ${reason}`,
          { saved_pages: savedPages, total_pages: totalPages },
        );
      }
      savedPages += batch.length;
      savedBytes += batchBytes;
    }
    options.onProgress?.({
      savedPages,
      totalPages,
      sentBytes: totalBytes,
      totalBytes,
      batchIndex: batches.length - 1,
      batchCount: batches.length,
      phase: "done",
      percent: 100,
    });
    return pages;
  },

  uploadZip: (chapterId: number, file: File) => {
    const formData = new FormData();
    formData.append("file", file);
    return http.post<ChapterPage[]>(`/v1/chapters/${chapterId}/upload-zip`, formData);
  },

  listPages: (chapterId: number) => http.get<ChapterPage[]>(`/v1/chapters/${chapterId}/pages`),

  reorderPages: (chapterId: number, pageIds: number[]) =>
    http.put<ChapterPage[]>(`/v1/chapters/${chapterId}/pages/reorder`, { page_ids: pageIds }),

  deletePage: (chapterId: number, pageId: number) =>
    http.delete<void>(`/v1/chapters/${chapterId}/pages/${pageId}`),

  clearAllPages: (chapterId: number) => http.delete<void>(`/v1/chapters/${chapterId}/pages`),

  triggerExtractPanels: (chapterId: number, pageIds?: number[]) =>
    http.post<PipelineTask>(
      `/v1/chapters/${chapterId}/extract-panels`,
      pageIds && pageIds.length > 0 ? { page_ids: pageIds } : undefined,
    ),

  extractPagePanels: (chapterId: number, pageId: number) =>
    http.post<ChapterPanel[]>(
      `/v1/chapters/${chapterId}/pages/${pageId}/extract-panels`,
      undefined,
      WORKER_WAIT,
    ),

  listPanels: (chapterId: number) =>
    http.get<ChapterPanel[]>(`/v1/chapters/${chapterId}/panels`),

  listPagePanels: (pageId: number) =>
    http.get<ChapterPanel[]>(`/v1/chapter-pages/${pageId}/panels`),

  updatePagePanels: (pageId: number, panels: PagePanelItem[]) =>
    http.put<ChapterPanel[]>(`/v1/chapter-pages/${pageId}/panels`, { panels }, WORKER_WAIT),

  reorderPanels: (chapterId: number, panelIds: number[]) =>
    http.put<ChapterPanel[]>(`/v1/chapters/${chapterId}/panels/reorder`, { panel_ids: panelIds }),

  deletePanel: (chapterId: number, panelId: number) =>
    http.delete<void>(`/v1/chapters/${chapterId}/panels/${panelId}`),

  getTask: (taskId: string) =>
    http.get<PipelineTask>(`/v1/tasks/${taskId}`),

  listChapterTasks: (chapterId: number, taskType?: string) =>
    http.get<PipelineTask[]>(`/v1/chapters/${chapterId}/tasks`, { task_type: taskType }),

  cancelTask: (taskId: string) =>
    http.post<PipelineTask>(`/v1/tasks/${taskId}/cancel`),

  // Module 06: Nhận diện lời thoại & OCR
  triggerExtractDialogues: (chapterId: number, options?: DialogueExtractOptions) =>
    http.post<PipelineTask>(`/v1/chapters/${chapterId}/extract-dialogues`, options || {}),

  extractSinglePageDialogues: (
    chapterId: number,
    pageId: number,
    options?: DialogueExtractOptions,
  ) =>
    http.post<PanelDialogue[]>(
      `/v1/chapters/${chapterId}/pages/${pageId}/extract-dialogues`,
      options || {},
      WORKER_WAIT,
    ),

  extractSinglePanelDialogues: (
    chapterId: number,
    panelId: number,
    options?: DialogueExtractOptions,
  ) =>
    http.post<PanelDialogue[]>(
      `/v1/chapters/${chapterId}/panels/${panelId}/extract-dialogues`,
      options || {},
      WORKER_WAIT,
    ),

  ocrBox: (
    chapterId: number,
    panelId: number,
    box: {
      bbox_x: number;
      bbox_y: number;
      bbox_width: number;
      bbox_height: number;
      ocr_engine?: string;
      apply_glossary?: boolean;
    },
  ) =>
    http.post<{ text: string; confidence: number; ocr_engine: string }>(
      `/v1/chapters/${chapterId}/panels/${panelId}/ocr-box`,
      box,
      WORKER_WAIT,
    ),

  listDialogues: (chapterId: number) =>
    http.get<PanelDialogue[]>(`/v1/chapters/${chapterId}/dialogues`),

  listPanelDialogues: (chapterId: number, panelId: number) =>
    http.get<PanelDialogue[]>(`/v1/chapters/${chapterId}/panels/${panelId}/dialogues`),

  updatePanelDialogues: (chapterId: number, panelId: number, dialogues: PanelDialogueItem[]) =>
    http.put<PanelDialogue[]>(`/v1/chapters/${chapterId}/panels/${panelId}/dialogues`, { dialogues }),

  deleteDialogue: (chapterId: number, dialogueId: number) =>
    http.delete<void>(`/v1/chapters/${chapterId}/dialogues/${dialogueId}`),

  listGlossaries: (projectId: number) =>
    http.get<ProjectGlossary[]>(`/v1/projects/${projectId}/glossaries`),

  createGlossary: (
    projectId: number,
    data: { term_source: string; term_target: string; category?: string },
  ) => http.post<ProjectGlossary>(`/v1/projects/${projectId}/glossaries`, data),

  updateGlossary: (
    projectId: number,
    glossaryId: number,
    data: { term_source?: string; term_target?: string; category?: string },
  ) => http.put<ProjectGlossary>(`/v1/projects/${projectId}/glossaries/${glossaryId}`, data),

  deleteGlossary: (projectId: number, glossaryId: number) =>
    http.delete<void>(`/v1/projects/${projectId}/glossaries/${glossaryId}`),
};
