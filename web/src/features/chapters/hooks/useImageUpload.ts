import { ApiError, errorMessage, isClientError } from "@crt/shared";
import { useCallback, useEffect, useRef, useState } from "react";

import { cancelUploadOnLeave, chapterApi, nextUploadBatch } from "../api/chapterApi";
import type { UploadSession } from "../types";
import type { UploadStatus } from "../components/UploadStatusTag";

/** Main coi lần tải là bị bỏ dở khi im lặng 15 phút (BT-04), nên báo thưa vẫn đủ. */
const PING_MS = 30_000;

export interface UploadItem {
  /** Cũng là mã ảnh gửi lên Main: gửi lại cùng mã thì Main không lưu thêm bản thứ hai */
  id: string;
  file: File;
  url: string;
  status: UploadStatus;
  error?: string;
  /** Ảnh hỏng / quá lớn: gửi lại vẫn lỗi, phải thay hoặc bỏ */
  invalid?: boolean;
}

/** paused: dừng vì có lỗi, chờ người dùng bấm Tiếp tục hoặc xử lý ảnh lỗi */
export type UploadPhase = "idle" | "running" | "finishing" | "paused";

const newItem = (file: File): UploadItem => ({
  id: crypto.randomUUID?.() ?? `${Date.now()}-${Math.random().toString(36).slice(2)}`,
  file,
  url: URL.createObjectURL(file),
  status: "waiting",
});

const isClosed = (err: unknown) =>
  err instanceof ApiError && (err.code === "upload_closed" || err.code === "upload_not_found");

/**
 * Tải ảnh theo phiên (D089): mở phiên, gửi từng lượt, lỗi thì dừng chờ "Tiếp tục", xong hết mới
 * hoàn tất. Rời trang khi chưa xong thì phiên bị huỷ và ảnh đã gửi được dọn.
 */
export function useImageUpload({
  open,
  onDone,
  idleWhenOpenFails = false,
}: {
  open: (totalFiles: number) => Promise<UploadSession>;
  onDone: (count: number) => void;
  /** Mở phiên không được (vd. trùng số chapter): quay về chưa bắt đầu để sửa thông tin */
  idleWhenOpenFails?: boolean;
}) {
  const [items, setItems] = useState<UploadItem[]>([]);
  const [phase, setPhaseState] = useState<UploadPhase>("idle");
  const [failure, setFailure] = useState<string | null>(null);
  const [sending, setSending] = useState(0); // phần của lượt đang gửi đã tới Main, 0..1

  // Bản mới nhất cho vòng lặp gửi ảnh (chạy qua nhiều lần render)
  const itemsRef = useRef(items);
  const phaseRef = useRef<UploadPhase>("idle");
  const sessionRef = useRef<UploadSession | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const optionsRef = useRef({ open, onDone, idleWhenOpenFails });
  optionsRef.current = { open, onDone, idleWhenOpenFails };

  const update = useCallback((change: (prev: UploadItem[]) => UploadItem[]) => {
    itemsRef.current = change(itemsRef.current);
    setItems(itemsRef.current);
  }, []);
  const patch = (match: (item: UploadItem) => boolean, values: Partial<UploadItem>) =>
    update((prev) => prev.map((it) => (match(it) ? { ...it, ...values } : it)));
  const setPhase = (next: UploadPhase) => {
    phaseRef.current = next;
    setPhaseState(next);
  };

  const resetStatuses = () =>
    patch((it) => !it.invalid, { status: "waiting", error: undefined });

  /** Phiên không còn ở Main: ảnh vẫn trong trình duyệt nên "Tiếp tục" gửi lại từ đầu được. */
  const sessionLost = (message: string) => {
    sessionRef.current = null;
    resetStatuses();
    setFailure(message);
    setPhase("paused");
  };

  const run = async ({ retryFailed = false } = {}) => {
    if (phaseRef.current === "running" || phaseRef.current === "finishing") return;
    const abort = new AbortController();
    abortRef.current = abort;
    setFailure(null);
    setPhase("running");
    if (retryFailed) {
      patch((it) => it.status === "error" && !it.invalid, { status: "waiting", error: undefined });
    }
    try {
      if (!sessionRef.current) {
        const session = await optionsRef.current.open(itemsRef.current.length);
        if (abort.signal.aborted) {
          cancelUploadOnLeave(session.id); // bấm Huỷ / rời trang trong lúc đang mở phiên
          return;
        }
        sessionRef.current = session;
      }
      const uploadId = sessionRef.current.id;
      for (;;) {
        const batch = nextUploadBatch(itemsRef.current.filter((it) => it.status === "waiting"));
        if (batch.length > 0) {
          const ids = new Set(batch.map((it) => it.id));
          setSending(0);
          patch((it) => ids.has(it.id), { status: "uploading", error: undefined });
          try {
            const results = await chapterApi.sendUploadFiles(
              uploadId,
              batch.map((it) => ({ key: it.id, file: it.file })),
              setSending,
              abort.signal,
            );
            const byKey = new Map(results.map((r) => [r.key, r]));
            update((prev) =>
              prev.map((it) => {
                const r = byKey.get(it.id);
                if (!r) return it;
                return r.ok
                  ? { ...it, status: "done" }
                  : { ...it, status: "error", error: r.error ?? "Lỗi", invalid: r.invalid };
              }),
            );
          } catch (err) {
            if (!abort.signal.aborted) {
              patch((it) => ids.has(it.id), { status: "error", error: errorMessage(err) });
            }
            throw err;
          }
          continue;
        }

        const failed = itemsRef.current.filter((it) => it.status === "error").length;
        if (failed > 0) {
          setFailure(`${failed} ảnh bị lỗi. Thay ảnh, thử lại hoặc bỏ các ảnh đó để hoàn tất.`);
          setPhase("paused");
          return;
        }
        setPhase("finishing");
        const keys = itemsRef.current.map((it) => it.id);
        try {
          await chapterApi.finishUpload(uploadId, keys);
        } catch (err) {
          if (!(err instanceof ApiError) || err.code !== "upload_incomplete") throw err;
          const missing = new Set(err.details.missing as string[]);
          if (missing.size === 0) throw err;
          patch((it) => missing.has(it.id), { status: "waiting" });
          setPhase("running");
          continue;
        }
        sessionRef.current = null;
        setPhase("idle");
        optionsRef.current.onDone(keys.length);
        return;
      }
    } catch (err) {
      if (abort.signal.aborted) return;
      if (isClosed(err)) {
        sessionLost(errorMessage(err));
        return;
      }
      setFailure(errorMessage(err));
      const notOpened = !sessionRef.current;
      setPhase(notOpened && optionsRef.current.idleWhenOpenFails ? "idle" : "paused");
    }
  };

  const add = (files: File[]) => update((prev) => [...prev, ...files.map(newItem)]);

  /** Dừng và bỏ các ảnh đã gửi. Ảnh vẫn còn trong danh sách để làm lại. */
  const cancel = async () => {
    abortRef.current?.abort();
    const session = sessionRef.current;
    sessionRef.current = null;
    setPhase("idle");
    setFailure(null);
    resetStatuses();
    if (session) await chapterApi.cancelUpload(session.id);
  };

  const clear = () => {
    itemsRef.current.forEach((it) => URL.revokeObjectURL(it.url));
    update(() => []);
  };

  const remove = (id: string) => {
    const target = itemsRef.current.find((it) => it.id === id);
    if (target) URL.revokeObjectURL(target.url);
    update((prev) => prev.filter((it) => it.id !== id));
    if (phaseRef.current !== "paused") return;
    // Vừa bỏ ảnh lỗi cuối cùng: các ảnh kia đã xong thì hoàn tất luôn
    if (itemsRef.current.length === 0) void cancel().catch(() => undefined);
    else if (itemsRef.current.every((it) => it.status === "done")) void run();
  };

  /** Ảnh mới vào đúng vị trí ảnh cũ. Mã mới, vì mã cũ có thể đã gắn với ảnh cũ ở Main. */
  const replace = (id: string, file: File) => {
    const target = itemsRef.current.find((it) => it.id === id);
    if (!target) return;
    URL.revokeObjectURL(target.url);
    update((prev) => prev.map((it) => (it.id === id ? newItem(file) : it)));
    if (phaseRef.current === "paused") void run();
  };

  const retry = (id: string) => {
    patch((it) => it.id === id, { status: "waiting", error: undefined });
    if (phaseRef.current === "paused") void run();
  };

  // ---------------------------------------------------------------- còn sống / rời trang

  const active = phase !== "idle";
  const lostRef = useRef(sessionLost);
  lostRef.current = sessionLost;
  useEffect(() => {
    if (!active) return;
    const timer = setInterval(async () => {
      const session = sessionRef.current;
      if (!session) return;
      let closed: boolean;
      try {
        closed = (await chapterApi.pingUpload(session.id)).status === "cancelled";
      } catch (err) {
        closed = isClientError(err) && isClosed(err); // mất mạng: lần sau báo lại
      }
      // Đang gửi thì chính lượt gửi sẽ nhận lỗi
      if (closed && sessionRef.current === session && phaseRef.current === "paused") {
        lostRef.current("Lần tải ảnh trước đã bị huỷ. Bấm Tiếp tục để tải lại từ đầu.");
      }
    }, PING_MS);
    const warn = (e: BeforeUnloadEvent) => {
      e.preventDefault();
      e.returnValue = ""; // Chrome cũ cần dòng này mới hỏi
    };
    window.addEventListener("beforeunload", warn);
    return () => {
      clearInterval(timer);
      window.removeEventListener("beforeunload", warn);
    };
  }, [active]);

  useEffect(() => {
    const leave = () => {
      const session = sessionRef.current;
      if (session) cancelUploadOnLeave(session.id);
    };
    window.addEventListener("pagehide", leave);
    return () => {
      window.removeEventListener("pagehide", leave);
      abortRef.current?.abort();
      leave();
      sessionRef.current = null;
      itemsRef.current.forEach((it) => URL.revokeObjectURL(it.url));
    };
  }, []);

  const done = items.filter((it) => it.status === "done").length;
  const uploading = items.filter((it) => it.status === "uploading").length;
  // Gửi tới Main ~30%, Main lưu lên Drive ~70% của 1 lượt (chặng lâu nhất)
  const percent = items.length
    ? Math.min(99, Math.round(((done + uploading * 0.3 * sending) / items.length) * 100))
    : 0;

  return {
    items,
    phase,
    phaseRef,
    failure,
    percent,
    done,
    /** Tiếp tục có ích: còn ảnh gửi lại được, hoặc chỉ thiếu bước hoàn tất */
    canContinue:
      phase === "paused" &&
      (items.some((it) => it.status !== "done" && !it.invalid) || !items.some((it) => it.invalid)),
    setItems: update,
    add,
    clear,
    run,
    cancel,
    remove,
    replace,
    retry,
  };
}

export type ImageUpload = ReturnType<typeof useImageUpload>;
