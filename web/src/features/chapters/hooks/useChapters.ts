import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { chapterApi, type UploadBatchProgress } from "../api/chapterApi";
import type { ChapterCreatePayload, ChapterUpdatePayload } from "../types";

export const CHAPTER_QUERY_KEYS = {
  list: (projectId: number, params?: unknown) => ["projects", projectId, "chapters", params] as const,
  detail: (chapterId: number) => ["chapters", chapterId] as const,
  pages: (chapterId: number) => ["chapters", chapterId, "pages"] as const,
};

export function useChapters(
  projectId: number,
  params?: { status?: string; page?: number; page_size?: number },
) {
  return useQuery({
    queryKey: CHAPTER_QUERY_KEYS.list(projectId, params),
    queryFn: () => chapterApi.list(projectId, params),
    enabled: Boolean(projectId),
    placeholderData: keepPreviousData,
  });
}

/** Số chapter kế tiếp. Danh sách xếp tăng dần và có phân trang nên phải xem trang cuối. */
export function useNextChapterNumber(projectId: number) {
  return useQuery({
    queryKey: ["projects", projectId, "chapters", "next-number"],
    queryFn: async () => {
      const pageSize = 100;
      const first = await chapterApi.list(projectId, { page: 1, page_size: pageSize });
      const lastPage = Math.ceil(first.total / pageSize);
      const last =
        lastPage > 1
          ? await chapterApi.list(projectId, { page: lastPage, page_size: pageSize })
          : first;
      return Math.max(0, ...last.items.map((c) => c.chapter_number)) + 1;
    },
    enabled: Boolean(projectId),
    // Người khác có thể vừa tạo chapter: luôn hỏi lại khi mở trang
    gcTime: 0,
  });
}

export function useChapter(chapterId: number) {
  return useQuery({
    queryKey: CHAPTER_QUERY_KEYS.detail(chapterId),
    queryFn: () => chapterApi.get(chapterId),
    enabled: Boolean(chapterId),
  });
}

/**
 * Link ảnh có chữ ký sống 6–12 giờ (D063). Trang mở lâu thì tự xin link mới mỗi giờ; trong cùng
 * khung 6 giờ link giữ nguyên nên trình duyệt không tải lại ảnh.
 */
export const MEDIA_URL_REFRESH_MS = 60 * 60 * 1000;

export function useChapterPages(chapterId: number) {
  return useQuery({
    queryKey: CHAPTER_QUERY_KEYS.pages(chapterId),
    queryFn: () => chapterApi.listPages(chapterId),
    enabled: Boolean(chapterId),
    refetchInterval: MEDIA_URL_REFRESH_MS,
  });
}

export function useCreateChapter(projectId: number) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (payload: ChapterCreatePayload) => chapterApi.create(projectId, payload),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["projects", projectId, "chapters"] });
    },
  });
}

export function useUpdateChapter(chapterId: number, projectId: number) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (payload: ChapterUpdatePayload) => chapterApi.update(chapterId, payload),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: CHAPTER_QUERY_KEYS.detail(chapterId) });
      queryClient.invalidateQueries({ queryKey: ["projects", projectId, "chapters"] });
    },
  });
}

export function useDeleteChapter(projectId: number) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (chapterId: number) => chapterApi.delete(chapterId),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["projects", projectId, "chapters"] });
    },
  });
}

export function useUploadImages(chapterId: number, projectId: number) {
  const queryClient = useQueryClient();
  return useMutation({
    // Chia nhiều lượt nhỏ, sắp theo tên file, báo tiến độ thật "Đã lưu X/N trang"
    mutationFn: ({
      files,
      onProgress,
    }: {
      files: File[];
      onProgress?: (progress: UploadBatchProgress) => void;
    }) => chapterApi.uploadImagesInBatches(chapterId, files, { order: "name", onProgress }),
    // Cả khi lỗi giữa chừng: các lượt trước đã lưu -> tải lại danh sách trang
    onSettled: () => {
      queryClient.invalidateQueries({ queryKey: CHAPTER_QUERY_KEYS.pages(chapterId) });
      queryClient.invalidateQueries({ queryKey: CHAPTER_QUERY_KEYS.detail(chapterId) });
      queryClient.invalidateQueries({ queryKey: ["projects", projectId, "chapters"] });
    },
  });
}

export function useUploadZip(chapterId: number, projectId: number) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (file: File) => chapterApi.uploadZip(chapterId, file),
    // Cả khi mất mạng / quá giờ: Main có thể đã lưu xong
    onSettled: () => {
      queryClient.invalidateQueries({ queryKey: CHAPTER_QUERY_KEYS.pages(chapterId) });
      queryClient.invalidateQueries({ queryKey: CHAPTER_QUERY_KEYS.detail(chapterId) });
      queryClient.invalidateQueries({ queryKey: ["projects", projectId, "chapters"] });
    },
  });
}

export function useReorderPages(chapterId: number) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (pageIds: number[]) => chapterApi.reorderPages(chapterId, pageIds),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: CHAPTER_QUERY_KEYS.pages(chapterId) });
    },
  });
}

export function useDeletePage(chapterId: number, projectId: number) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (pageId: number) => chapterApi.deletePage(chapterId, pageId),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: CHAPTER_QUERY_KEYS.pages(chapterId) });
      queryClient.invalidateQueries({ queryKey: CHAPTER_QUERY_KEYS.detail(chapterId) });
      queryClient.invalidateQueries({ queryKey: ["projects", projectId, "chapters"] });
    },
  });
}

export function useClearAllPages(chapterId: number, projectId: number) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: () => chapterApi.clearAllPages(chapterId),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: CHAPTER_QUERY_KEYS.pages(chapterId) });
      queryClient.invalidateQueries({ queryKey: CHAPTER_QUERY_KEYS.detail(chapterId) });
      queryClient.invalidateQueries({ queryKey: ["projects", projectId, "chapters"] });
    },
  });
}
