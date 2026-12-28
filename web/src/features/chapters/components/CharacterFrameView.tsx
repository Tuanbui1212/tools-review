import { errorMessage } from "@crt/shared";
import { App, Button, Checkbox, Empty, Select, Tag, Tooltip } from "antd";
import {
  forwardRef,
  useEffect,
  useImperativeHandle,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";

import type { CharacterActions } from "../hooks/useCharacters";
import { brokenImageSvg } from "../hooks/useMediaImage";
import type {
  Appearance,
  AppearanceItem,
  ChapterPage,
  ChapterPanel,
  Character,
  LiveCharacterResult,
  PanelDialogue,
  SpeakerItem,
} from "../types";
import { CardTitleRow } from "./CardTitleRow";
import { CharacterCanvas, type DraftBox } from "./CharacterCanvas";
import {
  characterColor,
  isDoubtfulLine,
  isSpoken,
  isUnknownLine,
  NewCharacterModal,
} from "./characterUi";
import { UploadStatusTag, type UploadStatus } from "./UploadStatusTag";

export type LivePanel = LiveCharacterResult | "waiting" | "detecting";

export interface FrameViewHandle {
  /** Lưu phần đang sửa của khung đang mở. false: lưu lỗi, phần sửa còn nguyên */
  flush: () => Promise<boolean>;
}

const KIND_LABEL: Record<string, string> = {
  speech: "Thoại",
  thought: "Suy nghĩ",
  narration: "Dẫn truyện",
  sfx: "Hiệu ứng",
};
const NO_LINES: PanelDialogue[] = [];
const NO_BOXES: Appearance[] = [];
const COLUMN = {
  display: "flex",
  flexDirection: "column",
  overflow: "hidden",
  background: "var(--crt-surface)",
  border: "1px solid var(--crt-border)",
  borderRadius: 12,
} as const;

function groupByPanel<T extends { chapter_panel_id: number }>(items: T[]) {
  const map = new Map<number, T[]>();
  for (const item of items) {
    const list = map.get(item.chapter_panel_id);
    if (list) list.push(item);
    else map.set(item.chapter_panel_id, [item]);
  }
  return map;
}

export const FrameView = forwardRef<
  FrameViewHandle,
  {
    pages: ChapterPage[];
    panels: ChapterPanel[];
    dialogues: PanelDialogue[];
    appearances: Appearance[];
    characters: Character[];
    actions: CharacterActions;
    live: Map<number, LivePanel>;
    canEdit: boolean;
    onlyReview: boolean;
    onOnlyReview: (value: boolean) => void;
    onDirtyChange: (dirty: boolean) => void;
  }
>(function FrameView(
  {
    pages,
    panels,
    dialogues,
    appearances,
    characters,
    actions,
    live,
    canEdit,
    onlyReview,
    onOnlyReview,
    onDirtyChange,
  },
  ref,
) {
  const editorRef = useRef<FrameViewHandle>(null);
  const [selectedId, setSelectedId] = useState<number | null>(null);
  // Sang khung khác bằng phím Tab thì chọn sẵn câu đầu / câu cuối
  const [enterAt, setEnterAt] = useState<"first" | "last" | null>(null);
  useImperativeHandle(ref, () => ({
    flush: async () => (await editorRef.current?.flush()) ?? true,
  }));

  const linesByPanel = useMemo(() => groupByPanel(dialogues), [dialogues]);
  const boxesByPanel = useMemo(() => groupByPanel(appearances), [appearances]);
  const pageNumber = useMemo(() => new Map(pages.map((p) => [p.id, p.page_number])), [pages]);
  const needsReview = (p: ChapterPanel) =>
    p.character_status !== "ok" ||
    (linesByPanel.get(p.id) ?? NO_LINES).some((d) => isUnknownLine(d) || isDoubtfulLine(d));
  // Khung đang mở luôn còn trong danh sách, để sửa xong câu cuối thì nó không biến mất ngay
  const shown = onlyReview ? panels.filter((p) => p.id === selectedId || needsReview(p)) : panels;
  const panel = panels.find((p) => p.id === selectedId) ?? shown[0];

  const open = async (id: number, at: "first" | "last" | null = null) => {
    if (id === panel?.id) return true;
    if (!(await (editorRef.current?.flush() ?? true))) return false;
    setEnterAt(at);
    setSelectedId(id);
    document.getElementById(`crt-frame-${id}`)?.scrollIntoView({ block: "nearest" });
    return true;
  };
  const step = (delta: 1 | -1) => {
    const next = shown[shown.findIndex((p) => p.id === panel?.id) + delta];
    if (next) void open(next.id, delta === 1 ? "first" : "last");
  };

  return (
    <div
      style={{
        display: "grid",
        gridTemplateColumns: "240px minmax(0, 1fr) 360px",
        gap: 16,
        height: "calc(100vh - 250px)",
        minHeight: 560,
      }}
    >
      <div style={COLUMN}>
        <div style={{ padding: "10px 14px", borderBottom: "1px solid var(--crt-border)" }}>
          <Checkbox checked={onlyReview} onChange={(e) => onOnlyReview(e.target.checked)}>
            Chỉ khung cần xem
          </Checkbox>
        </div>
        <div style={{ flex: 1, overflowY: "auto", padding: 8 }}>
          {shown.length === 0 && (
            <Empty
              style={{ marginTop: 40 }}
              description={onlyReview ? "Không còn khung nào cần xem" : "Chưa có khung tranh"}
            />
          )}
          {shown.map((p) => (
            <FrameItem
              key={p.id}
              panel={p}
              page={pageNumber.get(p.chapter_page_id)}
              active={p.id === panel?.id}
              live={live.get(p.id)}
              faces={(boxesByPanel.get(p.id) ?? NO_BOXES).filter((a) => !a.is_ignored).length}
              unknown={(linesByPanel.get(p.id) ?? NO_LINES).filter(isUnknownLine).length}
              onOpen={() => void open(p.id)}
            />
          ))}
        </div>
      </div>
      {panel ? (
        <PanelEditor
          key={panel.id}
          ref={editorRef}
          panel={panel}
          title={`Trang ${pageNumber.get(panel.chapter_page_id) ?? "?"} · Khung #${panel.panel_index_in_page}`}
          lines={linesByPanel.get(panel.id) ?? NO_LINES}
          remote={boxesByPanel.get(panel.id) ?? NO_BOXES}
          characters={characters}
          actions={actions}
          canEdit={canEdit && !live.has(panel.id)}
          enterAt={enterAt}
          onStep={step}
          onDirtyChange={onDirtyChange}
        />
      ) : (
        <div style={{ ...COLUMN, gridColumn: "2 / 4", justifyContent: "center" }}>
          <Empty description="Chọn một khung bên trái để xem" />
        </div>
      )}
    </div>
  );
});

function FrameItem({
  panel,
  page,
  active,
  live,
  faces,
  unknown,
  onOpen,
}: {
  panel: ChapterPanel;
  page?: number;
  active: boolean;
  live?: LivePanel;
  faces: number;
  unknown: number;
  onOpen: () => void;
}) {
  const result = typeof live === "object" ? live : undefined;
  let status: UploadStatus = "waiting";
  if (live === "detecting") status = "uploading";
  else if (!live || result) {
    const done = result?.status ?? panel.character_status;
    if (done) status = done === "ok" ? "done" : "error";
  }
  const error = result?.error ?? panel.character_error;
  return (
    <div
      id={`crt-frame-${panel.id}`}
      role="button"
      onClick={onOpen}
      style={{
        padding: "8px 10px",
        marginBottom: 8,
        borderRadius: 8,
        cursor: "pointer",
        border: active ? "2px solid var(--crt-blue)" : "1px solid var(--crt-border-strong)",
        background: active ? "rgba(24, 144, 255, 0.1)" : "var(--crt-item)",
      }}
    >
      <CardTitleRow
        title={`Khung ${panel.panel_index_in_page}`}
        sub={`Trang ${page ?? "?"}`}
        active={active}
        status={
          <Tooltip title={status === "error" ? error || "Nhận diện lỗi" : undefined}>
            <span>
              <UploadStatusTag status={status} activeLabel="Đang nhận diện" />
            </span>
          </Tooltip>
        }
      />
      <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
        <img
          src={panel.image_url ?? brokenImageSvg("Lỗi", 44)}
          alt=""
          loading="lazy"
          decoding="async"
          style={{
            width: 64,
            height: 46,
            objectFit: "cover",
            borderRadius: 4,
            background: "var(--crt-image-bg)",
          }}
        />
        <div style={{ fontSize: 11, color: "var(--crt-muted)", lineHeight: 1.6 }}>
          {faces || (result?.count ?? 0)} nhân vật
          {unknown > 0 && (
            <div style={{ color: "var(--crt-orange)", fontWeight: 600 }}>{unknown} câu chưa rõ</div>
          )}
        </div>
      </div>
    </div>
  );
}

type Choice = { character_id: number | null; is_extra: boolean };
type Selection = { line?: number; box?: number };

const PanelEditor = forwardRef<
  FrameViewHandle,
  {
    panel: ChapterPanel;
    title: string;
    lines: PanelDialogue[];
    remote: Appearance[];
    characters: Character[];
    actions: CharacterActions;
    canEdit: boolean;
    enterAt: "first" | "last" | null;
    onStep: (delta: 1 | -1) => void;
    onDirtyChange: (dirty: boolean) => void;
  }
>(function PanelEditor(
  {
    panel,
    title,
    lines,
    remote,
    characters,
    actions,
    canEdit: allowed,
    enterAt,
    onStep,
    onDirtyChange,
  },
  ref,
) {
  // Đang nhận diện lại chính khung này thì chưa sửa được
  const detecting = actions.detectPanel.isPending && actions.detectPanel.variables === panel.id;
  const canEdit = allowed && !detecting;
  const { message } = App.useApp();
  const rootRef = useRef<HTMLDivElement>(null);
  const spoken = useMemo(() => lines.filter(isSpoken), [lines]);
  const [selected, setSelected] = useState<Selection>(() => {
    const first = enterAt === "last" ? spoken[spoken.length - 1] : enterAt && spoken[0];
    return first ? { line: first.id } : {};
  });
  // null / rỗng: chưa sửa gì, hiện đúng dữ liệu đã lưu
  const [draftBoxes, setDraftBoxes] = useState<DraftBox[] | null>(null);
  const [draftSpeakers, setDraftSpeakers] = useState<Record<number, Choice>>({});
  const [drawing, setDrawing] = useState(false);
  // Đang đặt tên nhân vật mới cho câu / vùng nào
  const [naming, setNaming] = useState<Selection | null>(null);
  const tempKey = useRef(-1);

  const saved = useMemo<DraftBox[]>(
    () => remote.map((a) => ({ ...a, key: a.id })),
    [remote],
  );
  const boxes = draftBoxes ?? saved;
  const dirty = draftBoxes !== null || Object.keys(draftSpeakers).length > 0;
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

  const latest = useRef({ draftBoxes, draftSpeakers });
  latest.current = { draftBoxes, draftSpeakers };
  const saving = useRef<Promise<boolean> | null>(null);
  const flush = async (): Promise<boolean> => {
    if (saving.current) await saving.current;
    const sent = latest.current;
    if (!sent.draftBoxes && !Object.keys(sent.draftSpeakers).length) return true;
    const run = actions.savePanel
      .mutateAsync({
        panelId: panel.id,
        boxes:
          sent.draftBoxes?.map(
            (b): AppearanceItem => ({
              id: b.id,
              bbox_x: b.bbox_x,
              bbox_y: b.bbox_y,
              bbox_width: b.bbox_width,
              bbox_height: b.bbox_height,
              character_id: b.character_id,
              is_ignored: b.is_ignored,
            }),
          ) ?? null,
        speakers: Object.entries(sent.draftSpeakers).map(
          ([id, c]): SpeakerItem => ({ dialogue_id: Number(id), ...c }),
        ),
      })
      .then(
        () => {
          // Sửa tiếp trong lúc chờ lưu thì giữ lại phần đó
          setDraftBoxes((now) => (now === sent.draftBoxes ? null : now));
          setDraftSpeakers((now) => (now === sent.draftSpeakers ? {} : now));
          return true;
        },
        (err: unknown) => {
          message.error(`Chưa lưu được: ${errorMessage(err)}`);
          return false;
        },
      );
    saving.current = run;
    const ok = await run;
    saving.current = null;
    return ok;
  };
  useImperativeHandle(ref, () => ({ flush }));

  const names = useMemo(() => new Map(characters.map((c) => [c.id, c.name])), [characters]);
  const nameOf = (id: number | null) => (id === null ? "Chưa rõ" : (names.get(id) ?? "Chưa rõ"));
  const choiceOf = (d: PanelDialogue): Choice =>
    draftSpeakers[d.id] ?? { character_id: d.speaker_character_id, is_extra: d.speaker_is_extra };

  // Nhân vật trong khung đứng trước (trái sang phải), rồi người hay xuất hiện
  const inPanel = [
    ...new Set(
      [...boxes]
        .sort((a, b) => a.bbox_x - b.bbox_x)
        .filter((b) => !b.is_ignored && b.character_id !== null)
        .map((b) => b.character_id!),
    ),
  ].filter((id) => names.has(id));
  const ordered = [...inPanel, ...characters.map((c) => c.id).filter((id) => !inPanel.includes(id))];

  const editBoxes = (change: (list: DraftBox[]) => DraftBox[]) =>
    setDraftBoxes((now) => change(now ?? saved));
  const patchBox = (key: number, patch: Partial<DraftBox>) =>
    editBoxes((list) => list.map((b) => (b.key === key ? { ...b, ...patch } : b)));
  const choose = (target: Selection, choice: Choice) => {
    if (target.line !== undefined) {
      const id = target.line;
      setDraftSpeakers((now) => ({ ...now, [id]: choice }));
    } else if (target.box !== undefined) {
      patchBox(target.box, { character_id: choice.character_id, is_ignored: choice.is_extra });
    }
  };
  const removeBox = (box: DraftBox) => {
    // Vùng máy tìm ra mà xoá hẳn thì lần nhận diện sau lại hiện: chuyển thành "bỏ qua"
    if (box.source === "ai") patchBox(box.key, { is_ignored: true });
    else editBoxes((list) => list.filter((b) => b.key !== box.key));
    setSelected({});
  };
  const detectAgain = async () => {
    if (!(await flush())) return;
    try {
      const found = await actions.detectPanel.mutateAsync(panel.id);
      message.success(`Nhận diện xong: ${found.filter((a) => !a.is_ignored).length} nhân vật trong khung.`);
    } catch (err) {
      message.error(errorMessage(err));
    }
  };
  const createFor = async (name: string) => {
    try {
      const made = await actions.create.mutateAsync({ name });
      if (naming) choose(naming, { character_id: made.id, is_extra: false });
      return true;
    } catch (err) {
      message.error(errorMessage(err));
      return false;
    }
  };

  const onKey = useRef<(e: KeyboardEvent) => void>(() => undefined);
  onKey.current = (e) => {
    if (!canEdit || !rootRef.current?.offsetParent) return; // tab khác đang mở
    const modalOpen = [...document.querySelectorAll<HTMLElement>(".ant-modal-wrap")].some(
      (el) => getComputedStyle(el).display !== "none",
    );
    if (modalOpen) return;
    if ((e.ctrlKey || e.metaKey) && !e.altKey && e.key.toLowerCase() === "s") {
      e.preventDefault();
      if (!e.repeat) void flush();
      return;
    }
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    const el = e.target as HTMLElement | null;
    if (el?.closest?.("input, textarea, [contenteditable='true'], .ant-select")) return;
    if (e.key === "Tab" && (selected.line !== undefined || !spoken.length)) {
      e.preventDefault();
      const delta = e.shiftKey ? -1 : 1;
      const next = spoken[spoken.findIndex((d) => d.id === selected.line) + delta];
      if (next && spoken.length) setSelected({ line: next.id });
      else onStep(delta);
      return;
    }
    if (e.key === "Escape") {
      setDrawing(false);
      setSelected({});
      return;
    }
    if (selected.line === undefined && selected.box === undefined) return;
    if (/^[0-9]$/.test(e.key)) {
      const id = e.key === "0" ? null : ordered[Number(e.key) - 1];
      if (id !== undefined) choose(selected, { character_id: id, is_extra: false });
    } else if (e.key === "Delete" && selected.box !== undefined) {
      const box = boxes.find((b) => b.key === selected.box);
      if (box) removeBox(box);
    }
  };
  useEffect(() => {
    const listen = (e: KeyboardEvent) => onKey.current(e);
    window.addEventListener("keydown", listen);
    return () => window.removeEventListener("keydown", listen);
  }, []);
  useEffect(() => {
    if (selected.line === undefined) return;
    rootRef.current
      ?.querySelector(`[data-line="${selected.line}"]`)
      ?.scrollIntoView({ block: "nearest" });
  }, [selected.line]);

  const option = (id: number) => ({
    value: String(id),
    text: nameOf(id),
    label: (
      <span style={{ display: "flex", alignItems: "center", gap: 6 }}>
        <span
          style={{
            width: 10,
            height: 10,
            borderRadius: 3,
            background: characterColor(id),
            flexShrink: 0,
          }}
        />
        <span style={{ overflow: "hidden", textOverflow: "ellipsis" }}>{nameOf(id)}</span>
        {ordered.indexOf(id) < 9 && (
          <span style={{ marginLeft: "auto", fontSize: 11, color: "var(--crt-muted)" }}>
            {ordered.indexOf(id) + 1}
          </span>
        )}
      </span>
    ),
  });
  const picker = (target: Selection, value: Choice, extraLabel: string) => (
    <Select
      size="small"
      showSearch
      optionFilterProp="text"
      disabled={!canEdit}
      style={{ width: "100%" }}
      value={value.is_extra ? "extra" : value.character_id === null ? "none" : String(value.character_id)}
      onChange={(v: string) => {
        if (v === "new") setNaming(target);
        else
          choose(target, {
            character_id: v === "none" || v === "extra" ? null : Number(v),
            is_extra: v === "extra",
          });
        (document.activeElement as HTMLElement | null)?.blur(); // trả phím tắt về cho màn hình
      }}
      options={[
        ...(inPanel.length ? [{ label: "Trong khung", options: inPanel.map(option) }] : []),
        ...(ordered.length > inPanel.length
          ? [{ label: "Nhân vật khác", options: ordered.slice(inPanel.length).map(option) }]
          : []),
        {
          label: "Khác",
          options: [
            { value: "extra", text: extraLabel, label: extraLabel },
            { value: "none", text: "Chưa rõ", label: "Chưa rõ" },
            { value: "new", text: "Nhân vật mới", label: "+ Nhân vật mới…" },
          ],
        },
      ]}
    />
  );

  const current = lines.find((d) => d.id === selected.line);
  return (
    <>
      <CharacterCanvas
        panel={panel}
        boxes={boxes}
        lines={lines}
        nameOf={nameOf}
        selectedBox={selected.box ?? null}
        selectedLine={selected.line ?? null}
        speakerId={current ? choiceOf(current).character_id : null}
        canEdit={canEdit}
        drawing={drawing}
        onSelectBox={(key) => setSelected(key === null ? {} : { box: key })}
        onSelectLine={(id) => setSelected({ line: id })}
        onChangeBox={patchBox}
        onDraw={(rect) => {
          const key = tempKey.current--;
          editBoxes((list) => [
            ...list,
            { ...rect, key, character_id: null, is_ignored: false, source: "user" },
          ]);
          setDrawing(false);
          setSelected({ box: key });
        }}
        toolbar={
          allowed && (
            <>
              <Button
                size="small"
                type={drawing ? "primary" : "default"}
                disabled={!canEdit}
                onClick={() => setDrawing((v) => !v)}
              >
                {drawing ? "Kéo chuột quanh đầu nhân vật…" : "Vẽ thêm nhân vật"}
              </Button>
              <Tooltip title="Phần bạn đã sửa được giữ nguyên">
                <Button size="small" loading={detecting} onClick={() => void detectAgain()}>
                  Nhận diện lại khung này
                </Button>
              </Tooltip>
            </>
          )
        }
      />
      <div ref={rootRef} style={COLUMN}>
        <div
          style={{
            display: "flex",
            alignItems: "center",
            gap: 8,
            minHeight: 48,
            padding: "6px 14px",
            borderBottom: "1px solid var(--crt-border)",
          }}
        >
          <b style={{ flex: 1, fontSize: 13 }}>{title}</b>
          {canEdit && (
            <Tooltip title="Ctrl+S. Chuyển sang khung khác cũng tự lưu.">
              <Button
                size="small"
                type="primary"
                disabled={!dirty}
                loading={actions.savePanel.isPending}
                onClick={() => void flush()}
              >
                Lưu
              </Button>
            </Tooltip>
          )}
        </div>
        <div style={{ flex: 1, overflowY: "auto", padding: 12 }}>
          <Section>Ai nói câu nào</Section>
          {lines.length === 0 && <Note>Khung này không có lời thoại.</Note>}
          {lines.map((d) => {
            const active = selected.line === d.id;
            const touched = draftSpeakers[d.id] !== undefined;
            return (
              <div
                key={d.id}
                data-line={d.id}
                onClick={() => setSelected({ line: d.id })}
                style={card(active)}
              >
                <div style={{ display: "flex", gap: 6, alignItems: "center", marginBottom: 6 }}>
                  <Tag color="blue" style={{ margin: 0 }}>
                    #{d.dialogue_order}
                  </Tag>
                  <span style={{ fontSize: 11, color: "var(--crt-muted)" }}>
                    {KIND_LABEL[d.kind]}
                  </span>
                  {!touched && isDoubtfulLine(d) && (
                    <Tag color="warning" style={{ margin: "0 0 0 auto" }}>
                      Cần xem lại
                    </Tag>
                  )}
                </div>
                <div style={{ fontSize: 13, marginBottom: 8, whiteSpace: "pre-wrap" }}>
                  {d.clean_text || <i style={{ color: "var(--crt-muted)" }}>(không có chữ)</i>}
                </div>
                {isSpoken(d) ? (
                  <div onClick={(e) => e.stopPropagation()}>
                    {picker({ line: d.id }, choiceOf(d), "Người qua đường")}
                  </div>
                ) : (
                  <Note>Câu này không có người nói.</Note>
                )}
              </div>
            );
          })}
          <Section>Nhân vật trong khung</Section>
          {boxes.length === 0 && <Note>Chưa có nhân vật nào. Có thể vẽ thêm trên ảnh.</Note>}
          {boxes.map((b) => (
            <div
              key={b.key}
              onClick={() => setSelected({ box: b.key })}
              style={{ ...card(selected.box === b.key), display: "flex", gap: 8 }}
            >
              <div style={{ flex: 1, minWidth: 0 }} onClick={(e) => e.stopPropagation()}>
                {picker(
                  { box: b.key },
                  { character_id: b.character_id, is_extra: b.is_ignored },
                  "Bỏ qua (người qua đường, nhận nhầm)",
                )}
              </div>
              {canEdit && !(b.is_ignored && b.source === "ai") && (
                <Button
                  size="small"
                  danger
                  type="text"
                  onClick={(e) => {
                    e.stopPropagation();
                    removeBox(b);
                  }}
                >
                  Xoá
                </Button>
              )}
            </div>
          ))}
        </div>
        {canEdit && (
          <div
            style={{
              padding: "8px 14px",
              borderTop: "1px solid var(--crt-border)",
              fontSize: 11,
              color: "var(--crt-muted)",
            }}
          >
            <b>1–9</b> chọn nhân vật · <b>0</b> chưa rõ · <b>Tab</b> câu kế · <b>Delete</b> xoá vùng ·{" "}
            <b>Ctrl+S</b> lưu
          </div>
        )}
      </div>
      <NewCharacterModal
        open={naming !== null}
        onClose={() => setNaming(null)}
        onSubmit={createFor}
      />
    </>
  );
});

const card = (active: boolean) => ({
  padding: 10,
  marginBottom: 8,
  borderRadius: 8,
  cursor: "pointer",
  border: `1px solid ${active ? "var(--crt-blue)" : "var(--crt-border)"}`,
  boxShadow: active ? "0 0 0 1px var(--crt-blue)" : "none",
  background: active ? "rgba(24, 144, 255, 0.08)" : "var(--crt-bg)",
});

const Section = ({ children }: { children: ReactNode }) => (
  <div style={{ fontWeight: 700, fontSize: 12, margin: "4px 0 8px", color: "var(--crt-muted)" }}>
    {children}
  </div>
);
const Note = ({ children }: { children: ReactNode }) => (
  <div style={{ fontSize: 12, color: "var(--crt-muted)", marginBottom: 12 }}>{children}</div>
);
