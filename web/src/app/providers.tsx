import { AuthProvider, isClientError, setStaleStateListener, StudioThemeProvider } from "@crt/shared";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { useEffect, useState, type ReactNode } from "react";
import { createBrowserRouter, RouterProvider } from "react-router-dom";

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      // Dữ liệu còn mới trong 30 giây, không tự refetch vô ích khi re-render
      staleTime: 30_000,
      // Tắt tự động gọi lại API mỗi lần click/focus qua lại giữa các cửa sổ
      refetchOnWindowFocus: false,
      // Lỗi 4xx (sai quyền, không tìm thấy…) không thử lại; mất mạng / quá giờ / 5xx thử lại 1 lần.
      retry: (failureCount, error) => !isClientError(error) && failureCount < 1,
    },
  },
});

/**
 * Thao tác ghi bị 403 / 404 / 409: quyền hoặc dữ liệu đã đổi ở nơi khác (bị xoá khỏi dự án,
 * chapter / dự án bị xoá, người khác đang chạy task...). Tải lại mọi dữ liệu đang hiển thị để
 * giao diện khớp thực tế: mất quyền thì trang tự chuyển sang "không có quyền truy cập", nút sửa
 * biến mất. Gộp các lỗi liên tiếp trong 2 giây thành 1 lần tải lại.
 */
function useRefreshOnStaleState() {
  useEffect(() => {
    let last = 0;
    setStaleStateListener(() => {
      const now = Date.now();
      if (now - last < 2000) return;
      last = now;
      void queryClient.invalidateQueries();
    });
    return () => setStaleStateListener(null);
  }, []);
}

function StaleStateSync({ children }: { children: ReactNode }) {
  useRefreshOnStaleState();
  return <>{children}</>;
}

export function AppProviders({ children }: { children: ReactNode }) {
  // Data router (không phải BrowserRouter): useBlocker cần nó để hỏi lại khi rời trang đang tải ảnh
  const [router] = useState(() =>
    createBrowserRouter([
      {
        path: "*",
        element: (
          <AuthProvider client="web">
            <StaleStateSync>{children}</StaleStateSync>
          </AuthProvider>
        ),
      },
    ]),
  );
  return (
    <StudioThemeProvider>
      <QueryClientProvider client={queryClient}>
        <RouterProvider router={router} />
      </QueryClientProvider>
    </StudioThemeProvider>
  );
}
