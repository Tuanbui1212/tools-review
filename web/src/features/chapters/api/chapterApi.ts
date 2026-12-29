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
  Appearance,
  AppearanceItem,
  AppearancesAssignPayload,
  Chapter,
  ChapterCreatePayload,
  ChapterListResponse,
  ChapterPage,
  ChapterPanel,
  ChapterUpdatePayload,
  Character,
  CharacterPayload,
  MergeSuggestion,
  DialogueExtractOptions,
  Face,
  Material,
  PagePanelItem,
  PanelDialogue,
  PanelDialogueItem,
  PipelineTask,
  ProjectGlossary,
  SpeakerItem,
  UploadFileResult,
  UploadSession,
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

const fileNameCollator = new Intl.Collator(undefined, { numeric: true, sensitivity: "base" });

/** Sắp tự nhiên theo tên file (1.jpg, 2.jpg, 10.jpg), giống cách Main sắp. */
export function sortFilesByName(files: File[]): File[] {
  return [...files].sort((a, b) => fileNameCollator.compare(a.name, b.name));
}

/** Các ảnh đầu danh sách vừa 1 lượt gửi (luôn có ít nhất 1 ảnh nếu còn). */
export function nextUploadBatch<T extends { file: File }>(items: T[]): T[] {
  let bytes = 0;
  let count = 0;
  for (const { file } of items) {
    bytes += file.size;
    if (count >= UPLOAD_BATCH_MAX_FILES || (count > 0 && bytes > UPLOAD_BATCH_MAX_BYTES)) break;
    count += 1;
  }
  return items.slice(0, count);
}

/**
 * Huỷ lần tải khi trang đang đóng: `keepalive` để trình duyệt gửi nốt sau khi trang đã mất.
 * Không gửi được thì BT-04 tự huỷ sau 15 phút.
 */
export function cancelUploadOnLeave(uploadId: number): void {
  void fetch(`/api/v1/uploads/${uploadId}/cancel`, {
    method: "POST",
    keepalive: true,
    headers: { Authorization: `Bearer ${getAccessToken() ?? ""}` },
  }).catch(() => undefined);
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

  /** Cha hoặc con; xoá cha thì Main xoá kèm mọi tư liệu con */
  delete: (chapterId: number) => http.delete<void>(`/v1/chapters/${chapterId}`),

  listMaterials: (chapterId: number) =>
    http.get<Material[]>(`/v1/chapters/${chapterId}/materials`),

  createMaterial: (chapterId: number, payload: { page_ids: number[]; title?: string }) =>
    http.post<Material>(`/v1/chapters/${chapterId}/materials`, payload),

  saveMaterialPages: (materialId: number, pageIds: number[]) =>
    http.put<Material>(`/v1/materials/${materialId}/pages`, { page_ids: pageIds }),

  confirmMaterial: (materialId: number, pageIds: number[]) =>
    http.post<Material>(`/v1/materials/${materialId}/confirm`, { page_ids: pageIds }),

  duplicateMaterial: (materialId: number) =>
    http.post<Material>(`/v1/materials/${materialId}/duplicate`),

  startUpload: (chapterId: number, totalFiles: number) =>
    http.post<UploadSession>(`/v1/chapters/${chapterId}/uploads`, { total_files: totalFiles }),

  /** Tạo chapter mới kèm lần tải ảnh của nó: huỷ thì Main bỏ luôn chapter */
  startChapterUpload: (projectId: number, payload: ChapterCreatePayload, totalFiles: number) =>
    http.post<UploadSession>(`/v1/projects/${projectId}/chapter-uploads`, {
      ...payload,
      total_files: totalFiles,
    }),

  pingUpload: (uploadId: number) => http.post<UploadSession>(`/v1/uploads/${uploadId}/ping`),

  finishUpload: (uploadId: number, keys: string[]) =>
    http.post<UploadSession>(`/v1/uploads/${uploadId}/finish`, { keys }),

  cancelUpload: (uploadId: number) => http.post<void>(`/v1/uploads/${uploadId}/cancel`),

  /** Gửi 1 lượt ảnh. `onProgress`: phần (0..1) trình duyệt đã gửi tới Main. */
  sendUploadFiles: async (
    uploadId: number,
    items: { key: string; file: File }[],
    onProgress: (sent: number) => void,
    signal: AbortSignal,
  ): Promise<UploadFileResult[]> => {
    const send = () =>
      new Promise<UploadFileResult[]>((resolve, reject) => {
        const formData = new FormData();
        for (const { key, file } of items) {
          formData.append("files", file);
          formData.append("keys", key);
        }
        const xhr = new XMLHttpRequest();
        xhr.open("POST", `/api/v1/uploads/${uploadId}/files`);
        xhr.setRequestHeader("Authorization", `Bearer ${getAccessToken() ?? ""}`);
        xhr.upload.onprogress = (e) => {
          if (e.lengthComputable) onProgress(e.loaded / e.total);
        };
        const abort = () => xhr.abort();
        if (signal.aborted) {
          reject(new DOMException("Đã huỷ tải ảnh", "AbortError"));
          return;
        }
        signal.addEventListener("abort", abort);
        xhr.onloadend = () => signal.removeEventListener("abort", abort);
        xhr.onabort = () => reject(new DOMException("Đã huỷ tải ảnh", "AbortError"));
        xhr.onload = () => {
          let body: unknown = null;
          try {
            body = JSON.parse(xhr.responseText);
          } catch {
            // không phải JSON (lỗi proxy...)
          }
          if (xhr.status >= 200 && xhr.status < 300 && body) {
            resolve(body as UploadFileResult[]);
            return;
          }
          // Cùng kiểu lỗi với các API khác (ApiError có status + code) để giao diện xử lý chung
          const error = (
            body as { error?: { code?: string; message?: string; details?: Record<string, unknown> } } | null
          )?.error;
          reject(
            new ApiError(
              xhr.status,
              error?.code ?? "http_error",
              error?.message ?? `Lỗi tải ảnh lên máy chủ (${xhr.status})`,
              error?.details ?? {},
            ),
          );
        };
        xhr.onerror = () => reject(new NetworkError("network_error", NETWORK_ERROR_MESSAGE));
        xhr.timeout = UPLOAD_TIMEOUT_MS;
        xhr.ontimeout = () => reject(new NetworkError("timeout", TIMEOUT_MESSAGE));
        xhr.send(formData);
      });
    try {
      return await send();
    } catch (err) {
      // Access token hết hạn giữa chừng (15 phút): làm mới rồi gửi lại 1 lần
      if (!(err instanceof ApiError) || err.status !== 401) throw err;
      if (!(await recoverFromUnauthorized(err))) throw err;
      return send();
    }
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

  // Module 07: nhân vật, người nói, duyệt
  listCharacters: (projectId: number) =>
    http.get<Character[]>(`/v1/projects/${projectId}/characters`),

  createCharacter: (projectId: number, data: CharacterPayload) =>
    http.post<Character>(`/v1/projects/${projectId}/characters`, data),

  updateCharacter: (id: number, data: CharacterPayload) =>
    http.patch<Character>(`/v1/characters/${id}`, data),

  deleteCharacter: (id: number) => http.delete<void>(`/v1/characters/${id}`),

  mergeCharacter: (targetId: number, sourceId: number) =>
    http.post<Character>(`/v1/characters/${targetId}/merge`, { source_id: sourceId }),

  listMergeSuggestions: (chapterId: number) =>
    http.get<MergeSuggestion[]>(`/v1/chapters/${chapterId}/merge-suggestions`),

  listCharacterFaces: (id: number, page: number, pageSize = 60) =>
    http.get<{ items: Face[]; total: number }>(`/v1/characters/${id}/appearances`, {
      page,
      page_size: pageSize,
    }),

  triggerDetectCharacters: (chapterId: number, panelIds?: number[]) =>
    http.post<PipelineTask>(`/v1/chapters/${chapterId}/detect-characters`, {
      panel_ids: panelIds ?? null,
    }),

  detectPanelCharacters: (chapterId: number, panelId: number) =>
    http.post<Appearance[]>(
      `/v1/chapters/${chapterId}/panels/${panelId}/detect-characters`,
      undefined,
      WORKER_WAIT,
    ),

  listAppearances: (chapterId: number) =>
    http.get<Appearance[]>(`/v1/chapters/${chapterId}/appearances`),

  savePanelAppearances: (chapterId: number, panelId: number, appearances: AppearanceItem[]) =>
    http.put<Appearance[]>(`/v1/chapters/${chapterId}/panels/${panelId}/appearances`, {
      appearances,
    }),

  assignAppearances: (chapterId: number, data: AppearancesAssignPayload) =>
    http.post<Appearance[]>(`/v1/chapters/${chapterId}/appearances/assign`, data),

  setSpeakers: (chapterId: number, speakers: SpeakerItem[]) =>
    http.put<PanelDialogue[]>(`/v1/chapters/${chapterId}/speakers`, { speakers }),

  approveGateA: (chapterId: number) => http.post<Material>(`/v1/chapters/${chapterId}/gate-a`),

  unapproveGateA: (chapterId: number) => http.delete<Material>(`/v1/chapters/${chapterId}/gate-a`),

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
