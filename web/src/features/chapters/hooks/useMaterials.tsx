import { errorMessage } from "@crt/shared";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { App } from "antd";

import { chapterApi } from "../api/chapterApi";
import { isStageRunning, type Chapter, type Material } from "../types";
import { useDeleteChapter } from "./useChapters";

/** Bảng đang có tác vụ chạy: tự hỏi lại để trạng thái nhảy theo. */
const STAGE_REFRESH_MS = 8_000;

export function useMaterials(chapterId: number) {
  return useQuery({
    queryKey: ["chapters", chapterId, "materials"],
    queryFn: () => chapterApi.listMaterials(chapterId),
    enabled: Boolean(chapterId),
    refetchInterval: (query) =>
      query.state.data?.some((m) => isStageRunning(m.stage)) ? STAGE_REFRESH_MS : false,
  });
}

function useMaterialMutation<T>(projectId: number, mutationFn: (input: T) => Promise<Material>) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn,
    // Cả khi lỗi: người khác có thể vừa chốt / xoá bản này -> lấy lại dữ liệu mới
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: ["projects", projectId, "chapters"] });
      void queryClient.invalidateQueries({ queryKey: ["chapters"] });
    },
  });
}

export function useCreateMaterial(projectId: number, chapterId: number) {
  return useMaterialMutation(projectId, (input: { page_ids: number[]; title?: string }) =>
    chapterApi.createMaterial(chapterId, input),
  );
}

export function useSaveMaterialPages(projectId: number, materialId: number) {
  return useMaterialMutation(projectId, (pageIds: number[]) =>
    chapterApi.saveMaterialPages(materialId, pageIds),
  );
}

export function useConfirmMaterial(projectId: number, materialId: number) {
  return useMaterialMutation(projectId, (pageIds: number[]) =>
    chapterApi.confirmMaterial(materialId, pageIds),
  );
}

export function useDuplicateMaterial(projectId: number, materialId: number) {
  return useMaterialMutation<void>(projectId, () => chapterApi.duplicateMaterial(materialId));
}

/** Hỏi rồi xoá: con 1 lần xác nhận; cha có con thì nhắc trước rồi mới xác nhận. */
export function useConfirmDelete(projectId: number, onDeleted?: () => void) {
  const { modal, message } = App.useApp();
  const deleteMutation = useDeleteChapter(projectId);

  const remove = async (id: number, done: string) => {
    try {
      await deleteMutation.mutateAsync(id);
      message.success(done);
      onDeleted?.();
    } catch (err) {
      message.error(errorMessage(err));
    }
  };
  const danger = { okButtonProps: { danger: true }, cancelText: "Huỷ" };

  const deleteMaterial = (m: Pick<Material, "id" | "display_id">) =>
    modal.confirm({
      ...danger,
      title: `Xoá tư liệu con ${m.display_id}?`,
      content:
        "Khung đã cắt và lời thoại của tư liệu con này sẽ bị xoá theo. Ảnh gốc của tư liệu cha giữ nguyên.",
      okText: "Xoá",
      onOk: () => remove(m.id, `Đã xoá tư liệu con ${m.display_id}`),
    });

  const deleteParent = (chapter: Chapter, materials: Material[]) => {
    const confirmDelete = () =>
      modal.confirm({
        ...danger,
        title: `Xác nhận xoá tư liệu ${chapter.display_id}?`,
        content: materials.length
          ? `Xoá tư liệu cha cùng ${materials.length} tư liệu con. Bạn không tự khôi phục được.`
          : "Toàn bộ ảnh của tư liệu này sẽ bị xoá. Bạn không tự khôi phục được.",
        okText: materials.length ? "Xoá cả cha và con" : "Xoá",
        onOk: () => remove(chapter.id, `Đã xoá tư liệu ${chapter.display_id}`),
      });
    if (materials.length === 0) {
      confirmDelete();
      return;
    }
    modal.warning({
      okCancel: true,
      cancelText: "Huỷ",
      okText: "Tiếp tục",
      title: `Tư liệu ${chapter.display_id} đang có ${materials.length} tư liệu con`,
      content: (
        <>
          <p>Xoá tư liệu cha thì các tư liệu con dưới đây cũng bị xoá, kèm khung và lời thoại:</p>
          <p style={{ maxHeight: 160, overflowY: "auto", fontWeight: 600 }}>
            {materials.map((m) => m.display_id).join(", ")}
          </p>
        </>
      ),
      onOk: confirmDelete,
    });
  };

  return { deleteMaterial, deleteParent };
}
