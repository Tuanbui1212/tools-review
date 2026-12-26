import { useMutation, useQuery, useQueryClient, type QueryClient } from "@tanstack/react-query";

import { chapterApi } from "../api/chapterApi";
import type { DialogueExtractOptions, PanelDialogueItem } from "../types";

/** Có lời thoại là sang bước 2: trạng thái và khoá cắt khung của tư liệu con đổi theo. */
const refreshMaterials = (queryClient: QueryClient) =>
  void queryClient.invalidateQueries({ predicate: (q) => q.queryKey[2] === "materials" });

export function useChapterDialogues(chapterId: number) {
  return useQuery({
    queryKey: ["chapters", chapterId, "dialogues"],
    queryFn: () => chapterApi.listDialogues(chapterId),
    enabled: Boolean(chapterId),
  });
}

export function usePanelDialogues(chapterId: number, panelId: number | null) {
  return useQuery({
    queryKey: ["chapters", chapterId, "panels", panelId, "dialogues"],
    queryFn: () =>
      panelId ? chapterApi.listPanelDialogues(chapterId, panelId) : Promise.resolve([]),
    enabled: Boolean(chapterId && panelId),
  });
}

export function useTriggerExtractDialogues(chapterId: number) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (options?: DialogueExtractOptions) =>
      chapterApi.triggerExtractDialogues(chapterId, options),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["chapters", chapterId, "dialogues"] });
      refreshMaterials(queryClient);
    },
  });
}

export function useExtractSinglePageDialogues(chapterId: number) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ pageId, options }: { pageId: number; options?: DialogueExtractOptions }) =>
      chapterApi.extractSinglePageDialogues(chapterId, pageId, options),
    // Cả khi lỗi: Main lưu khung mới (bước 1) trước khi OCR (bước 2), nên OCR lỗi thì khung và
    // lời thoại cũ của trang cũng đã đổi
    onSettled: () => {
      queryClient.invalidateQueries({ queryKey: ["chapters", chapterId, "dialogues"] });
      refreshMaterials(queryClient);
      queryClient.invalidateQueries({ queryKey: ["chapters", chapterId, "panels"] });
      queryClient.invalidateQueries({ queryKey: ["chapter-pages"] });
    },
  });
}

export function useExtractSinglePanelDialogues(chapterId: number) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ panelId, options }: { panelId: number; options?: DialogueExtractOptions }) =>
      chapterApi.extractSinglePanelDialogues(chapterId, panelId, options),
    onSuccess: (data, variables) => {
      queryClient.setQueryData(
        ["chapters", chapterId, "panels", variables.panelId, "dialogues"],
        data,
      );
      queryClient.invalidateQueries({ queryKey: ["chapters", chapterId, "dialogues"] });
      refreshMaterials(queryClient);
      queryClient.invalidateQueries({
        queryKey: ["chapters", chapterId, "panels", variables.panelId, "dialogues"],
      });
    },
  });
}

export function useUpdatePanelDialogues(chapterId: number, panelId: number) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (dialogues: PanelDialogueItem[]) =>
      chapterApi.updatePanelDialogues(chapterId, panelId, dialogues),
    onSuccess: () => {
      refreshMaterials(queryClient);
      queryClient.invalidateQueries({
        queryKey: ["chapters", chapterId, "panels", panelId, "dialogues"],
      });
      queryClient.invalidateQueries({
        queryKey: ["chapters", chapterId, "dialogues"],
      });
    },
  });
}

export function useOcrBox(chapterId: number, panelId: number | null) {
  return useMutation({
    mutationFn: (box: {
      bbox_x: number;
      bbox_y: number;
      bbox_width: number;
      bbox_height: number;
      ocr_engine?: string;
      apply_glossary?: boolean;
    }) => {
      if (!panelId) throw new Error("Chưa chọn khung tranh");
      return chapterApi.ocrBox(chapterId, panelId, box);
    },
  });
}

export function useDeleteDialogue(chapterId: number) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (dialogueId: number) => chapterApi.deleteDialogue(chapterId, dialogueId),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["chapters", chapterId, "dialogues"] });
      refreshMaterials(queryClient);
    },
  });
}

export function useProjectGlossaries(projectId: number) {
  return useQuery({
    queryKey: ["projects", projectId, "glossaries"],
    queryFn: () => chapterApi.listGlossaries(projectId),
    enabled: Boolean(projectId),
  });
}

export function useCreateGlossary(projectId: number) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (data: { term_source: string; term_target: string; category?: string }) =>
      chapterApi.createGlossary(projectId, data),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["projects", projectId, "glossaries"] });
    },
  });
}

export function useUpdateGlossary(projectId: number) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({
      glossaryId,
      data,
    }: {
      glossaryId: number;
      data: { term_source?: string; term_target?: string; category?: string };
    }) => chapterApi.updateGlossary(projectId, glossaryId, data),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["projects", projectId, "glossaries"] });
    },
  });
}

export function useDeleteGlossary(projectId: number) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (glossaryId: number) => chapterApi.deleteGlossary(projectId, glossaryId),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["projects", projectId, "glossaries"] });
    },
  });
}

