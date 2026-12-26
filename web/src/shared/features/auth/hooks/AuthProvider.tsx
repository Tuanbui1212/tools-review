import { useQueryClient } from "@tanstack/react-query";
import { createContext, useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";

import { ApiError, isClientError, NETWORK_ERROR_MESSAGE, setAuthHandler } from "../../../lib/http";
import { authApi } from "../api/authApi";
import { sessionEndedMessage } from "../lib/messages";
import { refreshSession } from "../lib/refreshSession";
import {
  clearTokens,
  getAccessToken,
  getRefreshToken,
  getTokenUserId,
  peekRefreshToken,
  saveTokens,
} from "../lib/tokenStore";
import type { Client, User } from "../types";

export type AuthStatus = "loading" | "authenticated" | "anonymous";

export interface AuthContextValue {
  status: AuthStatus;
  user: User | null;
  /** Lý do phiên vừa kết thúc, hiện ở trang đăng nhập. */
  notice: string | null;
  clearNotice(): void;
  login(identifier: string, password: string): Promise<void>;
  logout(): Promise<void>;
  changePassword(currentPassword: string, newPassword: string): Promise<void>;
  updateDisplayName(displayName: string): Promise<void>;
}

export const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({ client, children }: { client: Client; children: ReactNode }) {
  const queryClient = useQueryClient();
  const [status, setStatus] = useState<AuthStatus>("loading");
  const [user, setUser] = useState<User | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  // Phiên đã kết thúc kèm lý do cụ thể: bước khôi phục phiên không ghi đè bằng lý do chung chung
  const sessionEndedRef = useRef(false);

  const endSession = useCallback(
    (code: string | null) => {
      sessionEndedRef.current = true;
      clearTokens(client);
      queryClient.clear();
      setUser(null);
      setStatus("anonymous");
      setNotice(code ? sessionEndedMessage(code) : null);
    },
    [client, queryClient],
  );

  useEffect(() => {
    setAuthHandler({
      getAccessToken,
      refresh: async () => {
        try {
          const previousUserId = getTokenUserId();
          await refreshSession(client);
          if (previousUserId !== null && previousUserId !== getTokenUserId()) {
            // Tab khác đã đăng nhập tài khoản khác: tải lại trang, không gửi tiếp thao tác của
            // người cũ bằng quyền của người mới.
            window.location.reload();
            // Chờ trang tải lại: trả false thì nơi gọi coi là hết phiên và xoá luôn token của người mới
            return new Promise<boolean>(() => {});
          }
          return true;
        } catch (error) {
          // Chỉ đăng xuất khi Main TỪ CHỐI refresh token (4xx). Mất mạng / Main lỗi 5xx:
          // giữ phiên, báo lỗi cho request đang chạy; mạng có lại thì dùng tiếp bình thường.
          if (isClientError(error)) {
            endSession(error.code);
            return false;
          }
          throw error;
        }
      },
      onSessionEnded: endSession,
    });
    return () => setAuthHandler(null);
  }, [client, endSession]);

  // Mở trang: còn refresh token thì khôi phục phiên.
  useEffect(() => {
    let cancelled = false;
    if (!getRefreshToken(client)) {
      setStatus("anonymous");
      return;
    }
    (async () => {
      try {
        if (!getAccessToken()) {
          await refreshSession(client);
        }
        const me = await authApi.me();
        if (!cancelled) {
          setUser(me);
          setStatus("authenticated");
        }
      } catch (error) {
        if (cancelled) return;
        if (isClientError(error)) {
          if (!sessionEndedRef.current) endSession(error.code);
        } else {
          // Mất mạng / Main tắt / Main lỗi 5xx: giữ token để lần sau vào lại được.
          setStatus("anonymous");
          setNotice(NETWORK_ERROR_MESSAGE);
        }
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [client, endSession]);

  const login = useCallback(
    async (identifier: string, password: string) => {
      saveTokens(client, await authApi.login(identifier, password, client));
      setUser(await authApi.me());
      setNotice(null);
      setStatus("authenticated");
    },
    [client],
  );

  const logout = useCallback(async () => {
    let ended = false;
    try {
      if (peekRefreshToken(client)) await authApi.logout(() => peekRefreshToken(client));
    } catch (error) {
      // Main không phản hồi vẫn đăng xuất ở phía trình duyệt.
      // 401: phiên của tab này đã chết từ trước, token đang lưu có thể là phiên mới của tab khác.
      ended = error instanceof ApiError && error.status === 401;
    } finally {
      if (!ended) getRefreshToken(client); // nhận token đang lưu là của tab này để endSession xoá
      endSession(null);
    }
  }, [client, endSession]);

  const changePassword = useCallback(
    async (currentPassword: string, newPassword: string) => {
      saveTokens(client, await authApi.changePassword(currentPassword, newPassword, client));
    },
    [client],
  );

  const updateDisplayName = useCallback(
    async (displayName: string) => {
      if (!user) return;
      setUser(await authApi.updateDisplayName(user.id, displayName));
    },
    [user],
  );

  const value = useMemo<AuthContextValue>(
    () => ({
      status,
      user,
      notice,
      clearNotice: () => setNotice(null),
      login,
      logout,
      changePassword,
      updateDisplayName,
    }),
    [status, user, notice, login, logout, changePassword, updateDisplayName],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}
