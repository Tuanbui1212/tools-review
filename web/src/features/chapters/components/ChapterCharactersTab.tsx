import { errorMessage, ListSkeleton } from "@crt/shared";
import { useQueryClient } from "@tanstack/react-query";
import { Alert, App, Button, Card, Empty, Modal, Popconfirm, Progress, Segmented, Space } from "antd";
import { useMemo, useRef, useState } from "react";

import { chapterApi } from "../api/chapterApi";
import {
  useAppearances,
  useCharacterActions,
  useCharacters,
  useRefreshCharacters,
} from "../hooks/useCharacters";
import { useChapterDialogues } from "../hooks/useDialogues";
import {
  useChapterPanels,
  useLastChapterTask,
  useResumeRunningTask,
  useTaskProgress,
} from "../hooks/usePanels";
import type {
  Appearance,
  Chapter,
  ChapterPage,
  ChapterPanel,
  Character,
  LiveCharacterResult,
  MaterialStage,
  PanelDialogue,
} from "../types";
import { FrameView, type FrameViewHandle, type LivePanel } from "./CharacterFrameView";
import { GalleryView } from "./CharacterGalleryView";
import { isDoubtfulLine, isUnknownLine } from "./characterUi";
import { UploadStatusSummary } from "./UploadStatusTag";

const NO_PANELS: ChapterPanel[] = [];
const NO_DIALOGUES: PanelDialogue[] = [];
const NO_APPEARANCES: Appearance[] = [];
const NO_CHARACTERS: Character[] = [];
const TASK = "ai.detect_characters";

/** Bước 3 (M07): nhận diện nhân vật, gán người nói, duyệt. */
export function ChapterCharactersTab({
  chapter,
  pages,
  stage,
  started,
  hasPermission,
  onDirtyChange,
}: {
  chapter: Chapter;
  pages: ChapterPage[];
  stage?: MaterialStage;
  /** Đã có kết quả nhận diện (bước 2 đã khoá) */
  started: boolean;
  hasPermission: boolean;
  onDirtyChange: (dirty: boolean) => void;
}) {
  const { message, modal } = App.useApp();
  const queryClient = useQueryClient();
  const panelsQuery = useChapterPanels(chapter.id);
  const dialoguesQuery = useChapterDialogues(chapter.id);
  const appearancesQuery = useAppearances(chapter.id);
  const charactersQuery = useCharacters(chapter.project_id);
  const queries = [panelsQuery, dialoguesQuery, appearancesQuery, charactersQuery];
  const panels = panelsQuery.data ?? NO_PANELS;
  const dialogues = dialoguesQuery.data ?? NO_DIALOGUES;
  const appearances = appearancesQuery.data ?? NO_APPEARANCES;
  const characters = charactersQuery.data ?? NO_CHARACTERS;

  const actions = useCharacterActions(chapter.project_id, chapter.id);
  const refresh = useRefreshCharacters(chapter.project_id, chapter.id);
  const frameRef = useRef<FrameViewHandle>(null);
  const [view, setView] = useState<"frames" | "people">("frames");
  const [onlyReview, setOnlyReview] = useState(false);
  const [onlyUnnamed, setOnlyUnnamed] = useState(false);
  const [approving, setApproving] = useState(false);
  const [taskId, setTaskId] = useState<string | null>(null);

  const task = useTaskProgress(
    taskId,
    (done) => {
      const failed = (done?.result?.failed_panels ?? []).length;
      if (failed) message.warning(`Nhận diện xong, còn ${failed} khung lỗi.`);
      else message.success("Đã nhận diện xong nhân vật.");
      void refresh();
      setTaskId(null);
    },
    (reason) => {
      message.error(`Nhận diện nhân vật thất bại: ${reason.split("\n")[0]}`);
      setTaskId(null);
      void refresh();
      // Có thể hệ thống vừa tự chạy lại dưới mã mới
      void queryClient.invalidateQueries({ queryKey: ["chapters", chapter.id, "tasks"] });
    },
  );
  const lastTask = useLastChapterTask(chapter.id, TASK);
  useResumeRunningTask(lastTask, taskId, setTaskId);

  const running = taskId !== null;
  const approved = stage === "gate_a_approved";
  const canEdit = hasPermission && !approved && !running;
  const failedPanels = panels.filter((p) => p.character_status === "error");
  const notRead = panels.filter((p) => p.ocr_status !== "ok").length;
  const ready = panels.length > 0 && notRead === 0;

  const live = useMemo(() => {
    const map = new Map<number, LivePanel>();
    if (!running) return map;
    const progress = task?.result?.live ? task.result : null;
    const resumed = lastTask.data?.task_id === taskId ? lastTask.data : null;
    const ids: number[] =
      progress?.run_panel_ids ??
      (task ?? resumed)?.payload?.panel_ids ??
      panels.map((p) => p.id);
    for (const id of ids) map.set(id, "waiting");
    for (const p of (progress?.panels ?? []) as LiveCharacterResult[]) map.set(p.panel_id, p);
    const now = ids.find((id) => map.get(id) === "waiting");
    if (now !== undefined && task?.status === "processing") map.set(now, "detecting");
    return map;
  }, [running, task, taskId, lastTask.data, panels]);

  const flush = async () => (await frameRef.current?.flush()) ?? true;
  const switchView = async (next: "frames" | "people") => {
    if (await flush()) setView(next);
  };

  const detect = async (panelIds?: number[]) => {
    if (!(await flush())) return;
    try {
      const sent = await actions.detect.mutateAsync(panelIds);
      setTaskId(sent.task_id);
    } catch (err) {
      message.error(errorMessage(err));
    }
  };
  const confirmDetect = () =>
    modal.confirm({
      title: started ? "Nhận diện lại nhân vật?" : "Nhận diện nhân vật?",
      content: started
        ? "Tên, vùng và người nói bạn đã sửa được giữ nguyên. Phần máy tự làm sẽ được làm lại."
        : `Máy tìm nhân vật trong ${panels.length} khung và đoán ai nói câu nào, mỗi khung mất vài giây. Khi có kết quả, lời thoại chỉ còn sửa được chữ và loại câu, không quét lại, thêm hay xoá bong bóng được nữa.`,
      okText: "Bắt đầu",
      cancelText: "Huỷ",
      onOk: () => detect(),
    });
  const cancel = async () => {
    try {
      await chapterApi.cancelTask(taskId!);
      setTaskId(null);
      message.info("Đã huỷ. Kết quả cũ được giữ nguyên.");
      void refresh();
    } catch (err) {
      message.error(errorMessage(err));
    }
  };
  const unapprove = async () => {
    try {
      await actions.unapprove.mutateAsync();
      message.success("Đã bỏ duyệt, sửa tiếp được.");
    } catch (err) {
      message.error(errorMessage(err));
    }
  };

  const loadError = queries.find((q) => q.error)?.error;
  if (loadError && queries.some((q) => !q.data)) {
    return (
      <Alert
        type="error"
        showIcon
        message={errorMessage(loadError)}
        action={<Button onClick={() => queries.forEach((q) => void q.refetch())}>Thử lại</Button>}
      />
    );
  }
  if (queries.some((q) => q.isLoading)) return <ListSkeleton rows={6} height={90} />;

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
      <Card styles={{ body: { padding: "12px 20px" } }}>
        <div style={{ display: "flex", justifyContent: "space-between", flexWrap: "wrap", gap: 12 }}>
          <Segmented
            value={view}
            onChange={(v) => void switchView(v as "frames" | "people")}
            options={[
              { value: "frames", label: "Theo khung" },
              { value: "people", label: "Theo nhân vật" },
            ]}
          />
          <Space wrap>
            {canEdit && failedPanels.length > 0 && (
              <Button danger onClick={() => void detect(failedPanels.map((p) => p.id))}>
                Nhận diện lại {failedPanels.length} khung lỗi
              </Button>
            )}
            {hasPermission && !approved && (
              <Button
                type={started ? "default" : "primary"}
                loading={running || actions.detect.isPending}
                disabled={!ready}
                onClick={confirmDetect}
              >
                {started ? "Nhận diện lại" : "Nhận diện nhân vật"}
              </Button>
            )}
            {canEdit && started && (
              <Button
                type="primary"
                onClick={async () => {
                  if (await flush()) setApproving(true);
                }}
              >
                Duyệt
              </Button>
            )}
            {hasPermission && approved && (
              <Popconfirm
                title="Bỏ duyệt để sửa tiếp?"
                okText="Bỏ duyệt"
                cancelText="Không"
                onConfirm={unapprove}
              >
                <Button loading={actions.unapprove.isPending}>Bỏ duyệt</Button>
              </Popconfirm>
            )}
          </Space>
        </div>
        {running && (
          <div style={{ marginTop: 12 }}>
            <div style={{ display: "flex", alignItems: "center", gap: 12 }}>
              <span style={{ flex: 1, fontSize: 13, fontWeight: 600, color: "var(--crt-blue)" }}>
                {task?.stage_message || "Đang chờ worker..."}
              </span>
              {hasPermission && (
                <Popconfirm
                  title="Huỷ nhận diện nhân vật?"
                  description="Kết quả đang làm dở bị bỏ, kết quả cũ giữ nguyên."
                  okText="Huỷ tác vụ"
                  okButtonProps={{ danger: true }}
                  cancelText="Không"
                  onConfirm={cancel}
                >
                  <Button size="small" danger>
                    Huỷ tác vụ
                  </Button>
                </Popconfirm>
              )}
            </div>
            <Progress percent={task?.progress ?? 0} status="active" />
            <UploadStatusSummary
              activeLabel="Đang nhận diện"
              statuses={[...live.values()].map((v) =>
                v === "waiting"
                  ? "waiting"
                  : v === "detecting"
                    ? "uploading"
                    : v.status === "ok"
                      ? "done"
                      : "error",
              )}
            />
          </div>
        )}
      </Card>
      {approved && (
        <Alert type="success" showIcon message="Đã duyệt nhân vật và lời thoại. Cả ba bước chỉ để xem." />
      )}
      {!ready && !started && (
        <Alert
          type="info"
          showIcon
          message={
            panels.length
              ? `Còn ${notRead} khung chưa đọc xong lời thoại. Hãy làm xong bước 2 trước.`
              : "Chưa có khung tranh. Hãy làm bước 1 và bước 2 trước."
          }
        />
      )}

      {!started && !running ? (
        ready && <Empty style={{ padding: 60 }} description="Chưa nhận diện nhân vật" />
      ) : view === "frames" ? (
        <FrameView
          ref={frameRef}
          pages={pages}
          panels={panels}
          dialogues={dialogues}
          appearances={appearances}
          characters={characters}
          actions={actions}
          live={live}
          canEdit={canEdit && started}
          onlyReview={onlyReview}
          onOnlyReview={setOnlyReview}
          onDirtyChange={onDirtyChange}
        />
      ) : (
        <GalleryView
          materialId={chapter.display_id}
          panels={panels}
          appearances={appearances}
          characters={characters}
          actions={actions}
          canEdit={canEdit && started}
          canEditCharacters={hasPermission && !running}
          onlyUnnamed={onlyUnnamed}
          onClearUnnamed={() => setOnlyUnnamed(false)}
        />
      )}
      {approving && (
        <ApproveModal
          panels={panels}
          dialogues={dialogues}
          appearances={appearances}
          characters={characters}
          onClose={() => setApproving(false)}
          onReview={() => {
            setApproving(false);
            setOnlyReview(true);
            setView("frames");
          }}
          onUnnamed={() => {
            setApproving(false);
            setOnlyUnnamed(true);
            setView("people");
          }}
          onApprove={async () => {
            try {
              await actions.approve.mutateAsync();
              setApproving(false);
              message.success("Đã duyệt nhân vật và lời thoại.");
            } catch (err) {
              message.error(errorMessage(err));
            }
          }}
          busy={actions.approve.isPending}
        />
      )}
    </div>
  );
}

function ApproveModal({
  panels,
  dialogues,
  appearances,
  characters,
  busy,
  onClose,
  onReview,
  onUnnamed,
  onApprove,
}: {
  panels: ChapterPanel[];
  dialogues: PanelDialogue[];
  appearances: Appearance[];
  characters: Character[];
  busy: boolean;
  onClose: () => void;
  onReview: () => void;
  onUnnamed: () => void;
  onApprove: () => Promise<void>;
}) {
  const used = new Set([
    ...appearances.filter((a) => !a.is_ignored).map((a) => a.character_id),
    ...dialogues.map((d) => d.speaker_character_id),
  ]);
  const rows = [
    {
      count: panels.filter((p) => p.character_status !== "ok").length,
      label: "khung chưa nhận diện được",
      go: onReview,
    },
    {
      count: dialogues.filter(isUnknownLine).length,
      label: "câu chưa rõ người nói, khi viết kịch bản sẽ do người dẫn truyện kể lại",
      go: onReview,
    },
    {
      count: dialogues.filter(isDoubtfulLine).length,
      label: "câu máy đoán chưa chắc, cần xem lại",
      go: onReview,
    },
    {
      count: characters.filter((c) => !c.is_named && used.has(c.id)).length,
      label: "nhân vật chưa đặt tên",
      go: onUnnamed,
    },
  ].filter((r) => r.count > 0);
  return (
    <Modal
      open
      title="Duyệt nhân vật và lời thoại"
      okText={rows.length ? "Vẫn duyệt" : "Duyệt"}
      cancelText="Để sau"
      confirmLoading={busy}
      onOk={() => void onApprove()}
      onCancel={onClose}
    >
      {rows.length ? (
        rows.map((r) => (
          <div
            key={r.label}
            style={{
              display: "flex",
              alignItems: "center",
              gap: 12,
              padding: "8px 0",
              borderBottom: "1px solid var(--crt-border-soft)",
            }}
          >
            <b style={{ minWidth: 32, fontSize: 18, color: "var(--crt-orange)" }}>{r.count}</b>
            <span style={{ flex: 1 }}>{r.label}</span>
            <Button size="small" onClick={r.go}>
              Xem
            </Button>
          </div>
        ))
      ) : (
        <p>Mọi câu thoại đã có người nói và mọi nhân vật đã có tên.</p>
      )}
      <p style={{ marginBottom: 0, color: "var(--crt-muted)" }}>
        Duyệt xong thì cả ba bước chỉ còn xem. Bỏ duyệt được khi chưa sang bước viết kịch bản.
      </p>
    </Modal>
  );
}
