/** Lỗi chuẩn từ Main: { "error": { "code", "message", "details" } }. */
export class ApiError extends Error {
  constructor(
    public readonly status: number,
    public readonly code: string,
    message: string,
    public readonly details: Record<string, unknown> = {},
  ) {
    super(message);
  }
}

/**
 * Không nhận được phản hồi từ Main: mất mạng, Main tắt, hoặc chờ quá lâu.
 * Khác ApiError (Main đã trả lỗi): không có nghĩa là hết phiên hay mất quyền.
 */
export class NetworkError extends Error {
  constructor(
    public readonly code: "network_error" | "timeout",
    message: string,
  ) {
    super(message);
    this.name = "NetworkError";
  }
}

export const NETWORK_ERROR_MESSAGE = "Không kết nối được tới máy chủ. Kiểm tra mạng rồi thử lại.";
export const TIMEOUT_MESSAGE = "Máy chủ phản hồi quá lâu, vui lòng thử lại.";

/** Thời gian chờ tối đa 1 request: API thường 30 giây, upload file 10 phút. */
export const REQUEST_TIMEOUT_MS = 30_000;
export const UPLOAD_TIMEOUT_MS = 10 * 60_000;

/** Lỗi 4xx từ Main (sai quyền, không tìm thấy, xung đột...): thử lại cũng vô ích. */
export function isClientError(error: unknown): error is ApiError {
  return error instanceof ApiError && error.status >= 400 && error.status < 500;
}

export interface AuthHandler {
  getAccessToken(): string | null;
  /** Lấy access token mới. Trả false nếu phiên đã kết thúc; mất mạng thì ném NetworkError
   * (giữ phiên, không đăng xuất). */
  refresh(): Promise<boolean>;
  /** Phiên không còn dùng được: bị đá, bị khoá, hết hạn. */
  onSessionEnded(code: string): void;
}

let authHandler: AuthHandler | null = null;

export function setAuthHandler(handler: AuthHandler | null): void {
  authHandler = handler;
}

/**
 * Gọi khi 1 thao tác ghi bị 403 / 404 / 409: quyền hoặc dữ liệu đã đổi ở nơi khác
 * (bị xoá khỏi dự án, chapter bị xoá, đang có task chạy...). App tải lại dữ liệu + quyền.
 */
type StaleStateListener = (error: ApiError) => void;
let staleStateListener: StaleStateListener | null = null;

export function setStaleStateListener(listener: StaleStateListener | null): void {
  staleStateListener = listener;
}

const STALE_STATE_STATUSES = new Set([403, 404, 409]);

// Phiên đã bị kết thúc hẳn thì không thử làm mới, vì refresh cũng sẽ thất bại.
const SESSION_ENDED_CODES = new Set(["session_replaced", "user_locked"]);

export type QueryValue = string | number | boolean | null | undefined;

export interface RequestOptions {
  /** Truyền hàm nếu nội dung phải tính lại khi gửi lần 2 sau khi làm mới token (đăng xuất). */
  body?: unknown;
  query?: Record<string, QueryValue>;
  /** false: không gắn token, không tự làm mới (login, refresh, health). */
  auth?: boolean;
  /** Huỷ request từ bên ngoài (người dùng bấm huỷ). */
  signal?: AbortSignal;
  /** Thời gian chờ tối đa (ms). Mặc định 30 giây, gửi file 10 phút. */
  timeoutMs?: number;
}

function buildUrl(path: string, query?: Record<string, QueryValue>): string {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(query ?? {})) {
    if (value !== undefined && value !== null && value !== "") params.set(key, String(value));
  }
  const search = params.toString();
  // Mọi request đi qua /api; Vite proxy chuyển tới Main (localhost:8000).
  return `/api${path}${search ? `?${search}` : ""}`;
}

/** Lỗi không kèm nội dung của Main (proxy trả lời thay, Main đang tắt...). */
function defaultMessage(status: number): string {
  if (status === 413) return "Dữ liệu gửi lên quá lớn.";
  if (status === 429) return "Thao tác quá nhanh, vui lòng thử lại sau ít phút.";
  if (status >= 500) return `Máy chủ đang gặp sự cố (${status}), vui lòng thử lại sau.`;
  return `Lỗi ${status}`;
}

async function toApiError(response: Response): Promise<ApiError> {
  let body: { error?: { code?: string; message?: string; details?: Record<string, unknown> } } = {};
  try {
    body = await response.json();
  } catch {
    // Không phải JSON (ví dụ lỗi proxy): dùng thông báo mặc định.
  }
  return new ApiError(
    response.status,
    body.error?.code ?? "http_error",
    body.error?.message ?? defaultMessage(response.status),
    body.error?.details ?? {},
  );
}

async function send(method: string, path: string, options: RequestOptions): Promise<Response> {
  const headers: Record<string, string> = { Accept: "application/json" };
  const body: unknown = typeof options.body === "function" ? options.body() : options.body;
  const isFormData = typeof FormData !== "undefined" && body instanceof FormData;
  if (body !== undefined && !isFormData) headers["Content-Type"] = "application/json";
  const token = options.auth === false ? null : authHandler?.getAccessToken();
  if (token) headers.Authorization = `Bearer ${token}`;

  // Mạng chập chờn có thể làm request treo mãi: tự huỷ sau thời gian chờ tối đa.
  const controller = new AbortController();
  let timedOut = false;
  const timer = setTimeout(
    () => {
      timedOut = true;
      controller.abort();
    },
    options.timeoutMs ?? (isFormData ? UPLOAD_TIMEOUT_MS : REQUEST_TIMEOUT_MS),
  );
  const onOuterAbort = () => controller.abort();
  options.signal?.addEventListener("abort", onOuterAbort);
  try {
    return await fetch(buildUrl(path, options.query), {
      method,
      headers,
      signal: controller.signal,
      body:
        body === undefined
          ? undefined
          : isFormData
            ? (body as BodyInit)
            : JSON.stringify(body),
    });
  } catch (error) {
    if (timedOut) throw new NetworkError("timeout", TIMEOUT_MESSAGE);
    if (options.signal?.aborted) throw error; // người dùng tự huỷ: giữ AbortError
    throw new NetworkError("network_error", NETWORK_ERROR_MESSAGE);
  } finally {
    clearTimeout(timer);
    options.signal?.removeEventListener("abort", onOuterAbort);
  }
}

let refreshPromise: Promise<boolean> | null = null;

/**
 * Xử lý 401: trả true nếu đã có access token mới (gửi lại request được), false nếu phiên đã kết
 * thúc. Dùng chung cho `http` và upload bằng XMLHttpRequest.
 */
export async function recoverFromUnauthorized(error: ApiError): Promise<boolean> {
  if (!authHandler) return false;
  if (SESSION_ENDED_CODES.has(error.code)) {
    authHandler.onSessionEnded(error.code);
    return false;
  }
  // Access token hết hạn: gộp tất cả request đồng thời vào 1 lần làm mới token duy nhất
  if (!refreshPromise) {
    refreshPromise = authHandler.refresh().finally(() => {
      refreshPromise = null;
    });
  }
  return refreshPromise;
}

export async function apiRequest<T>(
  method: string,
  path: string,
  options: RequestOptions = {},
): Promise<T> {
  let response = await send(method, path, options);

  if (response.status === 401 && options.auth !== false && authHandler) {
    const error = await toApiError(response);
    if (!(await recoverFromUnauthorized(error))) throw error;
    response = await send(method, path, options);
  }

  if (!response.ok) {
    const error = await toApiError(response);
    // Phiên bị đá đúng lúc đang gửi lại
    if (error.status === 401 && options.auth !== false && SESSION_ENDED_CODES.has(error.code)) {
      authHandler?.onSessionEnded(error.code);
    }
    if (method !== "GET" && STALE_STATE_STATUSES.has(error.status)) staleStateListener?.(error);
    throw error;
  }
  if (response.status === 204) return undefined as T;
  return (await response.json()) as T;
}

export const http = {
  get: <T>(path: string, query?: Record<string, QueryValue>, options: RequestOptions = {}) =>
    apiRequest<T>("GET", path, { ...options, query }),
  post: <T>(path: string, body?: unknown, options: RequestOptions = {}) =>
    apiRequest<T>("POST", path, { ...options, body }),
  put: <T>(path: string, body?: unknown, options: RequestOptions = {}) =>
    apiRequest<T>("PUT", path, { ...options, body }),
  patch: <T>(path: string, body?: unknown, options: RequestOptions = {}) =>
    apiRequest<T>("PATCH", path, { ...options, body }),
  delete: <T>(path: string, options: RequestOptions = {}) =>
    apiRequest<T>("DELETE", path, options),
};

/** Thông báo lỗi để hiện cho người dùng. */
export function errorMessage(error: unknown): string {
  if (error instanceof ApiError || error instanceof NetworkError) return error.message;
  return NETWORK_ERROR_MESSAGE;
}
