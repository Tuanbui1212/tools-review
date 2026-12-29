import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback } from "react";

import { chapterApi } from "../api/chapterApi";
import type {
  AppearanceItem,
  AppearancesAssignPayload,
  Character,
  CharacterPayload,
  SpeakerItem,
} from "../types";
import { MEDIA_URL_REFRESH_MS } from "./useChapters";

export function useCharacters(projectId: number) {
  return useQuery({
    queryKey: ["projects", projectId, "characters"],
    queryFn: () => chapterApi.listCharacters(projectId),
    refetchInterval: MEDIA_URL_REFRESH_MS,
  });
}

export function useAppearances(chapterId: number) {
  return useQuery({
    queryKey: ["chapters", chapterId, "appearances"],
    queryFn: () => chapterApi.listAppearances(chapterId),
  });
}

/** Ảnh của một nhân vật ở mọi tư liệu con. */
export function useCharacterFaces(characterId: number | null) {
  return useInfiniteQuery({
    queryKey: ["characters", characterId, "faces"],
    queryFn: ({ pageParam }) => chapterApi.listCharacterFaces(characterId!, pageParam),
    initialPageParam: 1,
    getNextPageParam: (last, all) =>
      all.reduce((n, p) => n + p.items.length, 0) < last.total ? all.length + 1 : undefined,
    enabled: characterId !== null,
  });
}

/** Tải lại mọi thứ phụ thuộc nhân vật. Chờ xong mới trả về, để màn hình không nháy số liệu cũ. */
export function useRefreshCharacters(projectId: number, chapterId: number) {
  const queryClient = useQueryClient();
  return useCallback(async () => {
    void queryClient.invalidateQueries({ predicate: (q) => q.queryKey[2] === "materials" });
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: ["projects", projectId, "characters"] }),
      queryClient.invalidateQueries({ queryKey: ["chapters", chapterId, "appearances"] }),
      queryClient.invalidateQueries({ queryKey: ["chapters", chapterId, "dialogues"] }),
      queryClient.invalidateQueries({ queryKey: ["chapters", chapterId, "panels"], exact: true }),
    ]);
    // Bỏ qua nhân vật vừa bị gộp / xoá: hỏi lại ảnh của người đó sẽ bị 404
    const left = queryClient.getQueryData<Character[]>(["projects", projectId, "characters"]);
    void queryClient.invalidateQueries({
      predicate: ({ queryKey: [kind, id] }) =>
        kind === "characters" && !!left?.some((c) => c.id === id),
    });
  }, [queryClient, projectId, chapterId]);
}

/** Mọi thao tác ghi của bước 3. Lỗi (kể cả 409 vì người khác vừa sửa) cũng tải lại dữ liệu. */
export function useCharacterActions(projectId: number, chapterId: number) {
  const onSettled = useRefreshCharacters(projectId, chapterId);
  return {
    create: useMutation({
      mutationFn: (data: CharacterPayload): Promise<Character> =>
        chapterApi.createCharacter(projectId, data),
      onSettled,
    }),
    update: useMutation({
      mutationFn: ({ id, data }: { id: number; data: CharacterPayload }) =>
        chapterApi.updateCharacter(id, data),
      onSettled,
    }),
    remove: useMutation({ mutationFn: chapterApi.deleteCharacter, onSettled }),
    merge: useMutation({
      mutationFn: ({ targetId, sourceId }: { targetId: number; sourceId: number }) =>
        chapterApi.mergeCharacter(targetId, sourceId),
      onSettled,
    }),
    /** Chỉ hỏi, không đổi dữ liệu nên không tải lại gì */
    suggestMerges: useMutation({ mutationFn: () => chapterApi.listMergeSuggestions(chapterId) }),
    assign: useMutation({
      mutationFn: (data: AppearancesAssignPayload) => chapterApi.assignAppearances(chapterId, data),
      onSettled,
    }),
    /** Vùng nhân vật trước, người nói sau: lưu vùng làm máy đoán lại các câu chưa ai chọn. */
    savePanel: useMutation({
      mutationFn: async ({
        panelId,
        boxes,
        speakers,
      }: {
        panelId: number;
        boxes: AppearanceItem[] | null;
        speakers: SpeakerItem[];
      }) => {
        if (boxes) await chapterApi.savePanelAppearances(chapterId, panelId, boxes);
        if (speakers.length) await chapterApi.setSpeakers(chapterId, speakers);
      },
      onSettled,
    }),
    detect: useMutation({
      mutationFn: (panelIds?: number[]) => chapterApi.triggerDetectCharacters(chapterId, panelIds),
      onSettled,
    }),
    detectPanel: useMutation({
      mutationFn: (panelId: number) => chapterApi.detectPanelCharacters(chapterId, panelId),
      onSettled,
    }),
    approve: useMutation({ mutationFn: () => chapterApi.approveGateA(chapterId), onSettled }),
    unapprove: useMutation({ mutationFn: () => chapterApi.unapproveGateA(chapterId), onSettled }),
  };
}

export type CharacterActions = ReturnType<typeof useCharacterActions>;
