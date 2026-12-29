import { errorMessage } from "@crt/shared";
import { Alert, App, Button, Empty, Modal, Spin } from "antd";
import { useEffect, useState } from "react";

import type { CharacterActions } from "../hooks/useCharacters";
import type { Appearance, ChapterPanel, Character, MergeSuggestion } from "../types";
import { CharacterAvatar, FaceCrop } from "./characterUi";

const FACES_SHOWN = 4;

/** Các cặp đã bấm "Khác người", nhớ trên trình duyệt này để lần sau không hỏi lại. */
function skippedKey(projectId: number) {
  return `crt:merge-skipped:${projectId}`;
}

function loadSkipped(projectId: number): Set<string> {
  try {
    const saved: unknown = JSON.parse(localStorage.getItem(skippedKey(projectId)) ?? "[]");
    return new Set(Array.isArray(saved) ? saved.map(String) : []);
  } catch {
    return new Set();
  }
}

const pairKey = (s: MergeSuggestion) => `${s.source_id}-${s.target_id}`;

/** Máy đưa ra các cặp có vẻ là cùng một người; người dùng xem ảnh rồi quyết từng cặp. */
export function MergeSuggestions({
  characters,
  faces,
  panelById,
  actions,
  onClose,
}: {
  characters: Character[];
  faces: Map<unknown, Appearance[]>;
  panelById: Map<number, ChapterPanel>;
  actions: CharacterActions;
  onClose: () => void;
}) {
  const { message } = App.useApp();
  const projectId = characters[0]?.project_id ?? 0;
  const [pairs, setPairs] = useState<MergeSuggestion[] | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const [skipped, setSkipped] = useState(() => loadSkipped(projectId));
  const { mutateAsync: ask } = actions.suggestMerges;

  const load = () => {
    setFailed(null);
    setPairs(null);
    ask().then(setPairs, (err: unknown) => setFailed(errorMessage(err)));
  };
  // Chỉ hỏi một lần lúc mở
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(load, []);

  const byId = new Map(characters.map((c) => [c.id, c]));
  // Mỗi nhóm chỉ hỏi một câu một lúc: người giống nhất mà chưa bị bấm "Khác người"
  const shown: { pair: MergeSuggestion; source: Character; target: Character }[] = [];
  const asked = new Set<number>();
  for (const pair of pairs ?? []) {
    const source = byId.get(pair.source_id);
    const target = byId.get(pair.target_id);
    if (!source || !target || asked.has(source.id) || skipped.has(pairKey(pair))) continue;
    asked.add(source.id);
    shown.push({ pair, source, target });
  }

  const skip = (pair: MergeSuggestion) => {
    const next = new Set(skipped).add(pairKey(pair));
    setSkipped(next);
    try {
      localStorage.setItem(skippedKey(projectId), JSON.stringify([...next]));
    } catch {
      // Trình duyệt chặn lưu: chỉ nhớ tới lúc đóng cửa sổ
    }
  };
  const merge = async (source: Character, target: Character) => {
    try {
      await actions.merge.mutateAsync({ targetId: target.id, sourceId: source.id });
      message.success(`Đã gộp ${source.name} vào ${target.name}`);
      // Nhóm vừa gộp có thể là đích của gợi ý khác: chuyển sang người nhận
      setPairs((now) =>
        (now ?? [])
          .filter((p) => p.source_id !== source.id)
          .map((p) => (p.target_id === source.id ? { ...p, target_id: target.id } : p))
          .filter((p) => p.source_id !== p.target_id),
      );
    } catch (err) {
      message.error(errorMessage(err));
    }
  };

  const side = (character: Character) => {
    const own = faces.get(character.id) ?? [];
    return (
      <div style={{ flex: "1 1 220px", minWidth: 0 }}>
        <div style={{ fontWeight: 600, marginBottom: 6 }}>
          {character.name}{" "}
          <span style={{ fontWeight: 400, fontSize: 12, color: "var(--crt-muted)" }}>
            {character.appearance_count} ảnh
          </span>
        </div>
        <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
          {own.length === 0 && <CharacterAvatar character={character} size={64} />}
          {own.slice(0, FACES_SHOWN).map((f) => {
            const panel = panelById.get(f.chapter_panel_id);
            return (
              <FaceCrop
                key={f.id}
                url={panel?.image_url}
                panelWidth={panel?.bbox_width ?? 1}
                panelHeight={panel?.bbox_height ?? 1}
                box={f}
                size={64}
              />
            );
          })}
        </div>
      </div>
    );
  };

  return (
    <Modal open title="Gợi ý gộp nhân vật" width={760} footer={null} onCancel={onClose}>
      <p style={{ color: "var(--crt-muted)", marginTop: 0 }}>
        Các nhóm có vẻ là cùng một người, giống nhất ở trên. Máy đoán có thể sai, hãy nhìn ảnh rồi
        chọn.
      </p>
      {failed ? (
        <Alert
          type="error"
          showIcon
          message={failed}
          action={
            <Button size="small" onClick={load}>
              Thử lại
            </Button>
          }
        />
      ) : pairs === null ? (
        <div style={{ textAlign: "center", padding: 40 }}>
          <Spin />
          <div style={{ marginTop: 12, color: "var(--crt-muted)" }}>Đang so các nhân vật…</div>
        </div>
      ) : shown.length === 0 ? (
        <Empty description="Không còn nhóm nào cần gộp" />
      ) : (
        <div style={{ maxHeight: "65vh", overflowY: "auto" }}>
          {shown.map(({ pair, source, target }) => (
            <div
              key={pairKey(pair)}
              style={{
                display: "flex",
                flexWrap: "wrap",
                gap: 12,
                alignItems: "center",
                padding: "12px 0",
                borderTop: "1px solid var(--crt-border)",
              }}
            >
              {side(source)}
              <span aria-hidden style={{ fontSize: 18, color: "var(--crt-muted)" }}>
                →
              </span>
              {side(target)}
              <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                <Button
                  type="primary"
                  size="small"
                  disabled={actions.merge.isPending}
                  loading={
                    actions.merge.isPending && actions.merge.variables?.sourceId === source.id
                  }
                  onClick={() => void merge(source, target)}
                >
                  Gộp
                </Button>
                <Button size="small" onClick={() => skip(pair)}>
                  Khác người
                </Button>
              </div>
            </div>
          ))}
        </div>
      )}
    </Modal>
  );
}
