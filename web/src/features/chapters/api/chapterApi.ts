import {
  ApiError,
  http,
  NETWORK_ERROR_MESSAGE,
  NetworkError,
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

  uploadImagesWithProgress: (
    chapterId: number,
    files: File[],
    onProgress?: (loaded: number, total: number, percent: number) => void,
    signal?: AbortSignal,
  ): Promise<ChapterPage[]> => {
    return new Promise((resolve, reject) => {
      const formData = new FormData();
      for (const file of files) {
        formData.append("files", file);
      }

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
        signal.addEventListener("abort", () => {
          xhr.abort();
          reject(new DOMException("Upload bị hủy bởi người dùng", "AbortError"));
        });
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
    http.post<ChapterPanel[]>(`/v1/chapters/${chapterId}/pages/${pageId}/extract-panels`),

  listPanels: (chapterId: number) =>
    http.get<ChapterPanel[]>(`/v1/chapters/${chapterId}/panels`),

  listPagePanels: (pageId: number) =>
    http.get<ChapterPanel[]>(`/v1/chapter-pages/${pageId}/panels`),

  updatePagePanels: (pageId: number, panels: PagePanelItem[]) =>
    http.put<ChapterPanel[]>(`/v1/chapter-pages/${pageId}/panels`, { panels }),

  reorderPanels: (chapterId: number, panelIds: number[]) =>
    http.put<ChapterPanel[]>(`/v1/chapters/${chapterId}/panels/reorder`, { panel_ids: panelIds }),

  deletePanel: (chapterId: number, panelId: number) =>
    http.delete<void>(`/v1/chapters/${chapterId}/panels/${panelId}`),

  getTask: (taskId: string) =>
    http.get<PipelineTask>(`/v1/tasks/${taskId}`),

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
    ),

  extractSinglePanelDialogues: (
    chapterId: number,
    panelId: number,
    options?: DialogueExtractOptions,
  ) =>
    http.post<PanelDialogue[]>(
      `/v1/chapters/${chapterId}/panels/${panelId}/extract-dialogues`,
      options || {},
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
