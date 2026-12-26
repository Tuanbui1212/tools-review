import type { Client, TokenPair } from "../types";

// Access token lưu trong bộ nhớ và sessionStorage (giữ được khi F5 reload tab);
// refresh token lưu localStorage để mở lại trình duyệt không phải đăng nhập lại (M01 spec 5.8).
let accessToken: string | null = null;
// Refresh token mà TAB NÀY đọc / ghi gần nhất: tab khác có thể đã đăng nhập lại bằng token mới hơn.
let ownRefreshToken: string | null = null;

const refreshKey = (client: Client) => `crt.${client}.refresh_token`;
const accessKey = (client: Client) => `crt.${client}.access_token`;

export function getAccessToken(): string | null {
  if (accessToken) return accessToken;
  try {
    const stored = sessionStorage.getItem(accessKey("web"));
    if (stored) {
      accessToken = stored;
      return stored;
    }
  } catch {
    // Trình duyệt chặn sessionStorage
  }
  return null;
}

/** Id tài khoản trong access token đang dùng (chỉ để so sánh, không dùng cho phân quyền). */
export function getTokenUserId(): string | null {
  try {
    const payload = (getAccessToken() ?? "").split(".")[1];
    return JSON.parse(atob(payload.replace(/-/g, "+").replace(/_/g, "/"))).sub ?? null;
  } catch {
    return null;
  }
}

/** Xem refresh token đang lưu mà KHÔNG nhận nó là của tab này (có thể do tab khác vừa đăng nhập). */
export function peekRefreshToken(client: Client): string | null {
  try {
    return localStorage.getItem(refreshKey(client));
  } catch {
    return null;
  }
}

export function getRefreshToken(client: Client): string | null {
  try {
    ownRefreshToken = localStorage.getItem(refreshKey(client));
    return ownRefreshToken;
  } catch {
    return null;
  }
}

export function saveTokens(client: Client, pair: TokenPair): void {
  accessToken = pair.access_token;
  ownRefreshToken = pair.refresh_token;
  try {
    sessionStorage.setItem(accessKey(client), pair.access_token);
    localStorage.setItem(refreshKey(client), pair.refresh_token);
  } catch {
    // Trình duyệt chặn storage: phiên chỉ còn đến khi đóng tab.
  }
}

/** Xoá token của tab này; phiên mới do tab khác tạo (đổi mật khẩu, đăng nhập lại) thì giữ nguyên. */
export function clearTokens(client: Client): void {
  accessToken = null;
  try {
    sessionStorage.removeItem(accessKey(client));
    if (localStorage.getItem(refreshKey(client)) === ownRefreshToken) {
      localStorage.removeItem(refreshKey(client));
    }
  } catch {
    // Bỏ qua: không có gì để xoá.
  }
}
