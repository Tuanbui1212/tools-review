import { errorMessage, LoadError, shouldShowLoadError, useAuth, ListSkeleton } from "@crt/shared";
import { Alert, App, Button, Card, Tabs, Tag } from "antd";
import { useEffect, useMemo, useState } from "react";
import { Navigate, useNavigate, useParams, useSearchParams } from "react-router-dom";

import { useProject } from "../../projects/hooks/useProjects";
import { ChapterCharactersTab } from "../components/ChapterCharactersTab";
import { ChapterDialoguesTab } from "../components/ChapterDialoguesTab";
import { ChapterPanelsTab } from "../components/ChapterPanelsTab";
import { MaterialStageTag } from "../components/MaterialStageTag";
import { PageSelectGrid, SelectAllCheckbox } from "../components/PageSelectGrid";
import { useChapter, useChapterPages } from "../hooks/useChapters";
import {
  useConfirmDelete,
  useConfirmMaterial,
  useDuplicateMaterial,
  useMaterials,
  useSaveMaterialPages,
} from "../hooks/useMaterials";
import { type Chapter, type ChapterPage, type MaterialStage, stageTab } from "../types";

const NO_PAGES: ChapterPage[] = [];

/** Tư liệu con: bản nháp thì chọn ảnh, đã chốt thì là Studio cắt khung + đọc thoại. */
export function MaterialPage() {
  const { projectId: projectParam, materialId: materialParam } = useParams();
  const projectId = Number(projectParam);
  const materialId = Number(materialParam);
  const navigate = useNavigate();
  const { message } = App.useApp();
  const { user: actor } = useAuth();

  const projectQuery = useProject(projectId);
  const materialQuery = useChapter(materialId);
  const pagesQuery = useChapterPages(materialId);
  const project = projectQuery.data;
  const material = materialQuery.data;
  const listQuery = useMaterials(material?.parent_id ?? 0);
  const info = listQuery.data?.find((m) => m.id === materialId);

  const duplicateMutation = useDuplicateMaterial(projectId, materialId);
  const goBack = () => navigate(`/projects/${projectId}`);
  const { deleteMaterial } = useConfirmDelete(projectId, goBack);
  const [dirty, setDirty] = useState(false);
  const { modal } = App.useApp();

  // Chờ biết chắc đang ở bước nào rồi mới mở Studio (danh sách trong cache có thể đã cũ)
  const [stageReadyFor, setStageReadyFor] = useState<number | null>(null);
  const stageKnown = Boolean(material?.parent_id) && !listQuery.isFetching;
  useEffect(() => {
    if (stageKnown) setStageReadyFor(materialId);
  }, [stageKnown, materialId]);

  if (projectQuery.isLoading || materialQuery.isLoading || pagesQuery.isLoading) {
    return (
      <StudioSkeleton />
    );
  }
  const loadError = projectQuery.error ?? materialQuery.error ?? pagesQuery.error;
  const loaded = Boolean(project && material && pagesQuery.data);
  if (shouldShowLoadError(loadError, loaded) || !project || !material || !pagesQuery.data) {
    return (
      <LoadError
        error={loadError}
        notFoundTitle="Không mở được tư liệu con"
        backLabel="Quay lại dự án"
        onBack={goBack}
        onRetry={() => {
          void projectQuery.refetch();
          void materialQuery.refetch();
          void pagesQuery.refetch();
        }}
      />
    );
  }
  if (material.parent_id === null) {
    return <Navigate to={`/projects/${projectId}/chapters/${material.id}`} replace />;
  }

  // Dự án đã xoá chỉ được xem (D061); quyền giống trang dự án
  const active = !project.deleted_at;
  const isAdmin = actor?.system_role === "admin";
  const canManage = active && (isAdmin || project.my_role === "owner");
  const hasPermission =
    canManage || (active && (actor?.system_role === "root" || project.my_role === "member"));
  const confirmed = material.confirmed_at !== null;

  const leave = () => {
    if (!dirty) {
      goBack();
      return;
    }
    modal.confirm({
      title: confirmed ? "Bỏ thay đổi chưa lưu?" : "Bỏ lựa chọn chưa lưu?",
      content: confirmed
        ? "Khung tranh hoặc lời thoại bạn vừa sửa chưa được lưu."
        : "Bạn đã đổi danh sách ảnh nhưng chưa bấm Lưu.",
      okText: "Bỏ thay đổi",
      cancelText: "Ở lại",
      okButtonProps: { danger: true },
      onOk: goBack,
    });
  };

  const duplicate = async () => {
    try {
      const copy = await duplicateMutation.mutateAsync();
      message.success(`Đã tạo tư liệu con ${copy.display_id}, bạn chọn lại ảnh rồi xác nhận`);
      navigate(`/projects/${projectId}/materials/${copy.id}`);
    } catch (err) {
      message.error(errorMessage(err));
    }
  };

  return (
    <div style={{ paddingBottom: 40 }}>
      <div
        style={{
          display: "flex",
          justifyContent: "space-between",
          alignItems: "center",
          flexWrap: "wrap",
          gap: 16,
          marginBottom: 24,
          paddingBottom: 16,
          borderBottom: "1px solid var(--crt-border)",
        }}
      >
        <div style={{ display: "flex", alignItems: "center", gap: 12, flexWrap: "wrap" }}>
          <Button onClick={leave}>← Quay lại</Button>
          <h1 style={{ margin: 0, fontSize: 20, fontWeight: 700, color: "var(--crt-text)" }}>
            {material.display_id}
            {material.title ? `: ${material.title}` : ""}
          </h1>
          {info && <MaterialStageTag stage={info.stage} />}
          <Tag>{material.total_pages} ảnh</Tag>
        </div>
        <div style={{ display: "flex", gap: 10 }}>
          {confirmed && hasPermission && (
            <Button loading={duplicateMutation.isPending} onClick={() => void duplicate()}>
              Tạo bản mới từ bản này
            </Button>
          )}
          {canManage && (
            <Button danger onClick={() => deleteMaterial(material)}>
              Xoá
            </Button>
          )}
        </div>
      </div>

      {confirmed && stageReadyFor !== materialId ? (
        <StudioSkeleton />
      ) : confirmed ? (
        <Studio
          key={material.id}
          material={material}
          pages={pagesQuery.data}
          hasPermission={hasPermission}
          stage={info?.stage}
          panelsLocked={info?.panels_locked ?? true}
          dialoguesLocked={info?.dialogues_locked ?? true}
          onDirtyChange={setDirty}
        />
      ) : (
        <DraftSelection
          key={material.id}
          projectId={projectId}
          parentId={material.parent_id}
          material={material}
          pages={pagesQuery.data}
          canEdit={hasPermission}
          onDirtyChange={setDirty}
        />
      )}
    </div>
  );
}

/** Khung chờ theo bố cục 3 cột của Studio. */
function StudioSkeleton() {
  return (
    <div role="status" aria-label="Đang tải tư liệu con">
      <ListSkeleton rows={1} height={44} style={{ marginBottom: 16 }} />
      <div style={{ display: "grid", gridTemplateColumns: "270px 1fr 300px", gap: 16 }}>
        <ListSkeleton rows={8} />
        <ListSkeleton rows={1} height={520} />
        <ListSkeleton rows={4} height={120} />
      </div>
    </div>
  );
}

function DraftSelection({
  projectId,
  parentId,
  material,
  pages,
  canEdit,
  onDirtyChange,
}: {
  projectId: number;
  parentId: number;
  material: Chapter;
  pages: ChapterPage[];
  canEdit: boolean;
  onDirtyChange: (dirty: boolean) => void;
}) {
  const { message, modal } = App.useApp();
  const parentPagesQuery = useChapterPages(parentId);
  const parentPages = parentPagesQuery.data ?? NO_PAGES;
  const saveMutation = useSaveMaterialPages(projectId, material.id);
  const confirmMutation = useConfirmMaterial(projectId, material.id);
  const busy = saveMutation.isPending || confirmMutation.isPending;

  const saved = useMemo(
    () => new Set(pages.flatMap((p) => (p.source_page_id === null ? [] : [p.source_page_id]))),
    [pages],
  );
  // null: chưa đổi gì so với bản đã lưu
  const [edited, setEdited] = useState<Set<number> | null>(null);
  const selected = edited ?? saved;
  // Ảnh vừa bị người khác xoá ở tư liệu cha thì không gửi lên nữa
  const pageIds = parentPages.filter((p) => selected.has(p.id)).map((p) => p.id);
  const dirty =
    edited !== null && (edited.size !== saved.size || [...edited].some((id) => !saved.has(id)));

  useEffect(() => {
    onDirtyChange(dirty);
    return () => onDirtyChange(false);
  }, [dirty, onDirtyChange]);
  useEffect(() => {
    if (!dirty) return;
    const warn = (e: BeforeUnloadEvent) => e.preventDefault();
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);

  const save = async () => {
    try {
      await saveMutation.mutateAsync(pageIds);
      setEdited(null);
      message.success(`Đã lưu ${pageIds.length} ảnh`);
    } catch (err) {
      message.error(errorMessage(err));
    }
  };

  const confirm = () =>
    modal.confirm({
      title: `Chốt ${pageIds.length} ảnh cho tư liệu con ${material.display_id}?`,
      content:
        "Chốt xong thì không thêm hay bớt ảnh được nữa. Muốn đổi ảnh phải tạo tư liệu con mới.",
      okText: "Xác nhận chốt",
      cancelText: "Xem lại",
      onOk: async () => {
        try {
          await confirmMutation.mutateAsync(pageIds);
          message.success("Đã chốt danh sách ảnh, bạn có thể cắt khung và đọc thoại");
        } catch (err) {
          message.error(errorMessage(err));
        }
      },
    });

  const grid = {
    pages: parentPages,
    selected,
    onChange: setEdited,
    disabled: !canEdit || busy,
  };
  return (
    <Card
      title={<SelectAllCheckbox {...grid} />}
      extra={
        canEdit && (
          <div style={{ display: "flex", gap: 10, alignItems: "center" }}>
            {dirty && <Tag color="warning">Chưa lưu</Tag>}
            <Button
              onClick={() => void save()}
              disabled={!dirty || pageIds.length === 0 || busy}
              loading={saveMutation.isPending}
            >
              Lưu
            </Button>
            <Button
              type="primary"
              onClick={confirm}
              disabled={pageIds.length === 0 || busy}
              loading={confirmMutation.isPending}
            >
              Xác nhận
            </Button>
          </div>
        )
      }
    >
      <p style={{ marginTop: 0, color: "var(--crt-text-muted)" }}>
        Ảnh sáng là ảnh đã chọn, ảnh mờ là ảnh chưa chọn. Bấm vào ảnh để thêm hoặc bỏ.
      </p>
      {parentPagesQuery.isError && !parentPagesQuery.data ? (
        <Alert
          type="error"
          showIcon
          message={errorMessage(parentPagesQuery.error)}
          action={<Button onClick={() => void parentPagesQuery.refetch()}>Thử lại</Button>}
        />
      ) : parentPagesQuery.isLoading ? (
        <ListSkeleton rows={2} height={240} />
      ) : (
        <PageSelectGrid {...grid} dimUnselected />
      )}
    </Card>
  );
}

function Studio({
  material,
  pages,
  hasPermission,
  stage,
  panelsLocked,
  dialoguesLocked,
  onDirtyChange,
}: {
  material: Chapter;
  pages: ChapterPage[];
  hasPermission: boolean;
  stage?: MaterialStage;
  panelsLocked: boolean;
  dialoguesLocked: boolean;
  onDirtyChange: (dirty: boolean) => void;
}) {
  const [searchParams, setSearchParams] = useSearchParams();
  // Không chỉ định tab: vào bước đang làm. Chốt lúc mở trang, để bước đổi giữa chừng (OCR xong,
  // bị huỷ...) không tự nhảy tab khi đang xem.
  const [initialTab] = useState(() => stageTab(stage));
  const param = searchParams.get("tab");
  const tab = ["panels", "dialogues", "characters"].includes(param ?? "") ? param! : initialTab;
  const approved = stage === "gate_a_approved";

  const [panelsDirty, setPanelsDirty] = useState(false);
  const [dialoguesDirty, setDialoguesDirty] = useState(false);
  const [charactersDirty, setCharactersDirty] = useState(false);
  const dirty = panelsDirty || dialoguesDirty || charactersDirty;
  useEffect(() => {
    onDirtyChange(dirty);
    return () => onDirtyChange(false);
  }, [dirty, onDirtyChange]);

  return (
    <Tabs
      activeKey={tab}
      onChange={(key) => setSearchParams({ tab: key }, { replace: true })}
      type="card"
      items={[
        {
          key: "panels",
          label: "1. Cắt khung tranh",
          children: (
            <>
              {hasPermission && panelsLocked && (
                <Alert
                  type="info"
                  showIcon
                  style={{ marginBottom: 16 }}
                  message="Đã sang bước đọc lời thoại nên phần cắt khung chỉ để xem."
                />
              )}
              <ChapterPanelsTab
                chapter={material}
                pages={pages}
                canEdit={hasPermission && !panelsLocked}
                onDirtyChange={setPanelsDirty}
              />
            </>
          ),
        },
        {
          key: "dialogues",
          label: "2. Đọc lời thoại",
          children: (
            <>
              {hasPermission && dialoguesLocked && (
                <Alert
                  type="info"
                  showIcon
                  style={{ marginBottom: 16 }}
                  message={
                    approved
                      ? "Tư liệu con đã duyệt nên lời thoại chỉ để xem. Muốn sửa thì bỏ duyệt ở tab Nhân vật."
                      : "Đã sang bước nhận diện nhân vật: vẫn sửa được chữ và loại câu, không thêm, xoá, di chuyển bong bóng hay quét lại cả khung được nữa."
                  }
                />
              )}
              <ChapterDialoguesTab
                chapter={material}
                pages={pages}
                canEdit={hasPermission && !approved}
                locked={dialoguesLocked}
                onDirtyChange={setDialoguesDirty}
              />
            </>
          ),
        },
        {
          key: "characters",
          label: "3. Nhân vật",
          children: (
            <ChapterCharactersTab
              chapter={material}
              pages={pages}
              stage={stage}
              started={dialoguesLocked}
              hasPermission={hasPermission}
              onDirtyChange={setCharactersDirty}
            />
          ),
        },
      ]}
    />
  );
}
