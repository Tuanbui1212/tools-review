import { CheckCircleFilled } from "@ant-design/icons";
import { errorMessage } from "@crt/shared";
import { App, Button, Empty, Form, Input, Modal, Select, Space, Tag, type InputRef } from "antd";
import { useMemo, useRef, useState } from "react";

import { useCharacterFaces, type CharacterActions } from "../hooks/useCharacters";
import type {
  Appearance,
  AppearancesAssignPayload,
  ChapterPanel,
  Character,
  CharacterPayload,
  Gender,
} from "../types";
import { MergeSuggestions } from "./CharacterMergeSuggestions";
import { characterColor, CharacterAvatar, FaceCrop, NewCharacterModal } from "./characterUi";

/** Mục đang mở: một nhân vật, "Chưa rõ" hoặc "Bỏ qua" */
type Group = number | "unknown" | "ignored";

const GENDERS: Record<Gender, string> = { unknown: "Chưa rõ", male: "Nam", female: "Nữ" };

export function GalleryView({
  materialId,
  panels,
  appearances,
  characters,
  actions,
  canEdit,
  canEditCharacters,
  onlyUnnamed,
  onClearUnnamed,
}: {
  /** Mã hiển thị của tư liệu con đang mở, vd. "1-C001" */
  materialId: string;
  panels: ChapterPanel[];
  appearances: Appearance[];
  characters: Character[];
  actions: CharacterActions;
  /** Sửa ảnh trong tư liệu con này (khoá khi đã duyệt) */
  canEdit: boolean;
  /** Đổi tên, gộp, xoá nhân vật của dự án */
  canEditCharacters: boolean;
  onlyUnnamed: boolean;
  onClearUnnamed: () => void;
}) {
  const { message, modal } = App.useApp();
  const [open, setOpen] = useState<Group | null>(null);
  const [picked, setPicked] = useState<Set<number>>(new Set());
  const [naming, setNaming] = useState<"character" | "split" | null>(null);
  const [editing, setEditing] = useState<Character | null>(null);
  const [merging, setMerging] = useState<Character | null>(null);
  const [suggesting, setSuggesting] = useState(false);

  const panelById = useMemo(() => new Map(panels.map((p) => [p.id, p])), [panels]);
  const groups = useMemo(() => {
    const map = new Map<Group, Appearance[]>();
    for (const a of appearances) {
      const key: Group = a.is_ignored ? "ignored" : (a.character_id ?? "unknown");
      map.set(key, [...(map.get(key) ?? []), a]);
    }
    return map;
  }, [appearances]);

  const show = (group: Group | null) => {
    setOpen(group);
    setPicked(new Set());
  };
  const run = async (work: Promise<unknown>, done: string) => {
    try {
      await work;
      message.success(done);
      return true;
    } catch (err) {
      message.error(errorMessage(err));
      return false;
    }
  };
  const assign = async (payload: Omit<AppearancesAssignPayload, "appearance_ids">, done: string) => {
    const ok = await run(
      actions.assign.mutateAsync({ appearance_ids: [...picked], ...payload }),
      done,
    );
    if (ok) setPicked(new Set());
    return ok;
  };

  const character = typeof open === "number" ? characters.find((c) => c.id === open) : undefined;
  // Nhân vật đang mở có thể vừa biến mất (gộp, xoá, hết ảnh): quay lại lưới
  const detail = open !== null && (typeof open !== "number" || character) ? open : null;

  if (detail === null) {
    const cards = characters.filter((c) => !onlyUnnamed || (!c.is_named && groups.has(c.id)));
    return (
      <div>
        <div style={{ display: "flex", gap: 8, marginBottom: 12, alignItems: "center" }}>
          {canEditCharacters && (
            <Button onClick={() => setNaming("character")}>Thêm nhân vật</Button>
          )}
          {canEdit && canEditCharacters && (
            <Button onClick={() => setSuggesting(true)}>Gợi ý gộp</Button>
          )}
          {onlyUnnamed && (
            <Tag closable color="warning" onClose={onClearUnnamed}>
              Chỉ nhân vật chưa đặt tên
            </Tag>
          )}
        </div>
        <div style={GRID}>
          {!onlyUnnamed && (
            <GroupCard
              title="Chưa rõ"
              faces={groups.get("unknown")}
              panelById={panelById}
              note="Bấm để gán cho nhân vật"
              onOpen={() => show("unknown")}
            />
          )}
          {cards.map((c) => (
            <div key={c.id} role="button" onClick={() => show(c.id)} style={CARD}>
              <CharacterAvatar character={c} size={72} />
              <div style={{ minWidth: 0 }}>
                <div style={NAME}>
                  <span style={{ ...DOT, background: characterColor(c.id) }} /> {c.name}
                </div>
                <div style={SUB}>
                  {groups.get(c.id)?.length ?? 0} ảnh ở đây · {c.appearance_count} ảnh cả dự án
                  <br />
                  {c.dialogue_count} câu nói
                </div>
                {!c.is_named && (
                  <Tag color="warning" style={{ marginTop: 4 }}>
                    Chưa đặt tên
                  </Tag>
                )}
              </div>
            </div>
          ))}
          {!onlyUnnamed && groups.has("ignored") && (
            <GroupCard
              title="Bỏ qua"
              faces={groups.get("ignored")}
              panelById={panelById}
              note="Người qua đường, nhận nhầm"
              onOpen={() => show("ignored")}
            />
          )}
        </div>
        {onlyUnnamed && cards.length === 0 && (
          <Empty description="Mọi nhân vật trong tư liệu con này đã có tên" />
        )}
        <NewCharacterModal
          open={naming === "character"}
          onClose={() => setNaming(null)}
          onSubmit={(name) => run(actions.create.mutateAsync({ name }), `Đã thêm ${name}`)}
        />
        {suggesting && (
          <MergeSuggestions
            characters={characters}
            faces={groups}
            panelById={panelById}
            actions={actions}
            onClose={() => setSuggesting(false)}
          />
        )}
      </div>
    );
  }

  const faces = groups.get(detail) ?? [];
  const toggle = (id: number) =>
    setPicked((now) => {
      const next = new Set(now);
      if (!next.delete(id)) next.add(id);
      return next;
    });

  return (
    <div>
      <div style={{ display: "flex", gap: 12, alignItems: "center", flexWrap: "wrap" }}>
        <Button onClick={() => show(null)}>← Tất cả nhân vật</Button>
        {character && <CharacterAvatar character={character} size={44} />}
        <div style={{ flex: 1, minWidth: 160 }}>
          <div style={{ fontWeight: 700, fontSize: 16 }}>
            {character?.name ?? (detail === "unknown" ? "Chưa rõ" : "Bỏ qua")}
          </div>
          <div style={SUB}>
            {character
              ? `${GENDERS[character.gender] === "Chưa rõ" ? "Chưa rõ giới tính" : GENDERS[character.gender]} · ${character.dialogue_count} câu nói${character.description ? ` · ${character.description}` : ""}`
              : `${faces.length} ảnh`}
          </div>
        </div>
        {character && canEditCharacters && (
          <Space wrap>
            <Button type={character.is_named ? "default" : "primary"} onClick={() => setEditing(character)}>
              {character.is_named ? "Sửa thông tin" : "Đặt tên"}
            </Button>
            <Button disabled={characters.length < 2} onClick={() => setMerging(character)}>
              Gộp vào nhân vật khác
            </Button>
            <Button
              danger
              onClick={() =>
                modal.confirm({
                  title: `Xoá nhân vật ${character.name}?`,
                  content: `${character.appearance_count} ảnh và ${character.dialogue_count} câu nói của người này, ở mọi tư liệu con, sẽ thành "Chưa rõ".`,
                  okText: "Xoá",
                  okButtonProps: { danger: true },
                  cancelText: "Huỷ",
                  onOk: () => run(actions.remove.mutateAsync(character.id), "Đã xoá nhân vật"),
                })
              }
            >
              Xoá
            </Button>
          </Space>
        )}
      </div>

      {canEdit && faces.length > 0 && (
        <div style={TOOLS}>
          <Button
            size="small"
            onClick={() =>
              setPicked(picked.size === faces.length ? new Set() : new Set(faces.map((f) => f.id)))
            }
          >
            {picked.size === faces.length ? "Bỏ chọn hết" : "Chọn hết"}
          </Button>
          <span style={{ fontSize: 12, color: "var(--crt-muted)" }}>Đã chọn {picked.size} ảnh</span>
          <Select
            size="small"
            showSearch
            optionFilterProp="label"
            style={{ width: 220 }}
            placeholder="Chuyển sang nhân vật…"
            value={null}
            disabled={!picked.size}
            loading={actions.assign.isPending}
            onChange={(v: number | null) =>
              void assign(
                { action: "assign", character_id: v === 0 ? null : v },
                `Đã chuyển ${picked.size} ảnh`,
              )
            }
            options={[
              ...characters
                .filter((c) => c.id !== detail)
                .map((c) => ({ value: c.id, label: c.name })),
              ...(detail !== "unknown" ? [{ value: 0, label: "Chưa rõ" }] : []),
            ]}
          />
          <Button size="small" disabled={!picked.size} onClick={() => setNaming("split")}>
            Tách thành nhân vật mới
          </Button>
          <Button
            size="small"
            disabled={!picked.size}
            onClick={() =>
              void (detail === "ignored"
                ? assign({ action: "restore" }, "Đã đưa ảnh trở lại")
                : assign({ action: "ignore" }, `Đã bỏ qua ${picked.size} ảnh`))
            }
          >
            {detail === "ignored" ? "Thôi bỏ qua" : "Bỏ qua"}
          </Button>
          {character && picked.size === 1 && (
            <Button
              size="small"
              onClick={() =>
                void run(
                  actions.update.mutateAsync({
                    id: character.id,
                    data: { avatar_appearance_id: [...picked][0] },
                  }),
                  "Đã đổi ảnh đại diện",
                )
              }
            >
              Đặt làm ảnh đại diện
            </Button>
          )}
        </div>
      )}

      {faces.length === 0 ? (
        <Empty style={{ margin: "32px 0" }} description="Không có ảnh nào trong tư liệu con này" />
      ) : (
        <div style={{ display: "flex", flexWrap: "wrap", gap: 10, marginTop: 12 }}>
          {faces.map((f) => {
            const panel = panelById.get(f.chapter_panel_id);
            const on = picked.has(f.id);
            return (
              <div
                key={f.id}
                role={canEdit ? "checkbox" : undefined}
                aria-checked={canEdit ? on : undefined}
                onClick={canEdit ? () => toggle(f.id) : undefined}
                style={{
                  position: "relative",
                  cursor: canEdit ? "pointer" : "default",
                  borderRadius: 10,
                  outline: on ? "3px solid var(--crt-blue)" : "1px solid var(--crt-border)",
                }}
              >
                <FaceCrop
                  url={panel?.image_url}
                  panelWidth={panel?.bbox_width ?? 1}
                  panelHeight={panel?.bbox_height ?? 1}
                  box={f}
                  size={112}
                />
                {on && (
                  <CheckCircleFilled
                    style={{
                      position: "absolute",
                      top: 6,
                      right: 6,
                      fontSize: 20,
                      color: "var(--crt-blue)",
                      background: "#fff",
                      borderRadius: "50%",
                    }}
                  />
                )}
                <div style={{ fontSize: 11, textAlign: "center", padding: 3, color: "var(--crt-muted)" }}>
                  Khung {panel?.panel_number ?? "?"}
                </div>
              </div>
            );
          })}
        </div>
      )}
      {character && <OtherFaces character={character} materialId={materialId} />}

      <NewCharacterModal
        open={naming === "split"}
        title={`Tách ${picked.size} ảnh thành nhân vật mới`}
        optional
        onClose={() => setNaming(null)}
        onSubmit={(name) => assign({ action: "new", name: name || undefined }, "Đã tách nhân vật")}
      />
      {editing && (
        <EditModal
          character={editing}
          onClose={() => setEditing(null)}
          onSave={(data) =>
            run(actions.update.mutateAsync({ id: editing.id, data }), "Đã lưu nhân vật")
          }
        />
      )}
      {merging && (
        <MergeModal
          source={merging}
          characters={characters}
          onClose={() => setMerging(null)}
          onMerge={async (target) => {
            const ok = await run(
              actions.merge.mutateAsync({ targetId: target.id, sourceId: merging.id }),
              `Đã gộp ${merging.name} vào ${target.name}`,
            );
            if (ok) show(target.id);
            return ok;
          }}
        />
      )}
    </div>
  );
}

/** Ảnh của nhân vật ở các tư liệu con khác: chỉ xem. */
function OtherFaces({ character, materialId }: { character: Character; materialId: string }) {
  const query = useCharacterFaces(character.id);
  const faces = (query.data?.pages ?? [])
    .flatMap((p) => p.items)
    .filter((f) => f.material_display_id !== materialId);
  if (!faces.length && !query.hasNextPage) return null;
  return (
    <div style={{ marginTop: 24 }}>
      <div style={{ fontWeight: 700, marginBottom: 8 }}>Ở tư liệu con khác</div>
      <div style={{ display: "flex", flexWrap: "wrap", gap: 10 }}>
        {faces.map((f) => (
          <div key={f.id} style={{ opacity: 0.85 }}>
            <FaceCrop
              url={f.image_url}
              panelWidth={f.panel_width}
              panelHeight={f.panel_height}
              box={f}
              size={84}
            />
            <div style={{ fontSize: 11, textAlign: "center", color: "var(--crt-muted)" }}>
              {f.material_display_id}
            </div>
          </div>
        ))}
      </div>
      {query.hasNextPage && (
        <Button
          size="small"
          style={{ marginTop: 8 }}
          loading={query.isFetchingNextPage}
          onClick={() => void query.fetchNextPage()}
        >
          Xem thêm
        </Button>
      )}
    </div>
  );
}

function GroupCard({
  title,
  faces = [],
  panelById,
  note,
  onOpen,
}: {
  title: string;
  faces?: Appearance[];
  panelById: Map<number, ChapterPanel>;
  note: string;
  onOpen: () => void;
}) {
  const first = faces[0];
  const panel = first && panelById.get(first.chapter_panel_id);
  return (
    <div role="button" onClick={onOpen} style={{ ...CARD, borderStyle: "dashed" }}>
      {panel ? (
        <FaceCrop
          url={panel.image_url}
          panelWidth={panel.bbox_width}
          panelHeight={panel.bbox_height}
          box={first}
          size={72}
          style={{ filter: "grayscale(1)" }}
        />
      ) : (
        <div
          style={{ width: 72, height: 72, borderRadius: 8, background: "var(--crt-inset)", flexShrink: 0 }}
        />
      )}
      <div>
        <div style={NAME}>{title}</div>
        <div style={SUB}>
          {faces.length} ảnh
          <br />
          {faces.length ? note : ""}
        </div>
      </div>
    </div>
  );
}

function EditModal({
  character,
  onClose,
  onSave,
}: {
  character: Character;
  onClose: () => void;
  onSave: (data: CharacterPayload) => Promise<boolean>;
}) {
  const [form] = Form.useForm<{
    name: string;
    gender: Gender;
    aliases: string[];
    description: string;
  }>();
  const [busy, setBusy] = useState(false);
  const nameRef = useRef<InputRef>(null);
  const submit = async () => {
    const values = await form.validateFields().catch(() => null);
    if (!values) return;
    setBusy(true);
    const ok = await onSave({ ...values, name: values.name.trim() });
    setBusy(false);
    if (ok) onClose();
  };
  return (
    <Modal
      open
      title={character.is_named ? "Sửa nhân vật" : "Đặt tên nhân vật"}
      okText="Lưu"
      cancelText="Huỷ"
      confirmLoading={busy}
      onOk={() => void submit()}
      onCancel={onClose}
      afterOpenChange={(shown) => shown && nameRef.current?.focus()}
    >
      <Form
        form={form}
        layout="vertical"
        onFinish={() => void submit()}
        initialValues={{
          name: character.is_named ? character.name : "",
          gender: character.gender,
          aliases: character.aliases,
          description: character.description ?? "",
        }}
      >
        <Form.Item
          name="name"
          label="Tên"
          rules={[{ required: true, whitespace: true, message: "Hãy nhập tên" }]}
        >
          <Input
            ref={nameRef}
            maxLength={255}
            placeholder={character.name}
            onPressEnter={() => void submit()}
          />
        </Form.Item>
        <Form.Item name="gender" label="Giới tính">
          <Select
            options={(Object.keys(GENDERS) as Gender[]).map((g) => ({ value: g, label: GENDERS[g] }))}
          />
        </Form.Item>
        <Form.Item name="aliases" label="Tên gọi khác">
          <Select mode="tags" open={false} suffixIcon={null} placeholder="Gõ tên rồi bấm Enter" />
        </Form.Item>
        <Form.Item name="description" label="Mô tả ngắn" style={{ marginBottom: 0 }}>
          <Input.TextArea maxLength={5000} autoSize={{ minRows: 2, maxRows: 6 }} />
        </Form.Item>
      </Form>
    </Modal>
  );
}

function MergeModal({
  source,
  characters,
  onClose,
  onMerge,
}: {
  source: Character;
  characters: Character[];
  onClose: () => void;
  onMerge: (target: Character) => Promise<boolean>;
}) {
  const [targetId, setTargetId] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  const target = characters.find((c) => c.id === targetId);
  return (
    <Modal
      open
      title={`Gộp ${source.name} vào nhân vật khác`}
      okText="Gộp"
      cancelText="Huỷ"
      okButtonProps={{ disabled: !target, danger: true }}
      confirmLoading={busy}
      onCancel={onClose}
      onOk={async () => {
        if (!target) return;
        setBusy(true);
        const ok = await onMerge(target);
        setBusy(false);
        if (ok) onClose();
      }}
    >
      <Select
        autoFocus
        showSearch
        optionFilterProp="label"
        style={{ width: "100%" }}
        placeholder="Chọn nhân vật giữ lại"
        value={targetId}
        onChange={setTargetId}
        options={characters
          .filter((c) => c.id !== source.id)
          .map((c) => ({ value: c.id, label: c.name }))}
      />
      {target && (
        <div style={{ display: "flex", alignItems: "center", gap: 12, marginTop: 16 }}>
          <CharacterAvatar character={source} size={64} />→
          <CharacterAvatar character={target} size={64} />
          <div style={{ fontSize: 13 }}>
            Chuyển <b>{source.appearance_count} ảnh</b> và <b>{source.dialogue_count} câu nói</b> ở mọi
            tư liệu con. Không hoàn tác được.
          </div>
        </div>
      )}
    </Modal>
  );
}

const GRID = {
  display: "grid",
  gridTemplateColumns: "repeat(auto-fill, minmax(250px, 1fr))",
  gap: 12,
} as const;
const CARD = {
  display: "flex",
  gap: 12,
  padding: 12,
  cursor: "pointer",
  borderRadius: 12,
  border: "1px solid var(--crt-border)",
  background: "var(--crt-surface)",
} as const;
const NAME = { fontWeight: 700, overflow: "hidden", textOverflow: "ellipsis" } as const;
const SUB = { fontSize: 12, color: "var(--crt-muted)" } as const;
const DOT = { display: "inline-block", width: 10, height: 10, borderRadius: 3 } as const;
const TOOLS = {
  display: "flex",
  gap: 8,
  alignItems: "center",
  flexWrap: "wrap",
  marginTop: 12,
  padding: 10,
  borderRadius: 8,
  background: "var(--crt-inset)",
} as const;
