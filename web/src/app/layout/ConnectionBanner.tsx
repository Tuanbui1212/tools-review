import { useQueryClient } from "@tanstack/react-query";
import { Alert } from "antd";
import { useEffect, useRef, useState } from "react";

/**
 * Dải báo mất mạng ở đầu trang. Có mạng lại: báo "đã kết nối lại" vài giây và tải lại dữ liệu
 * đang hiển thị (tiến độ task, danh sách trang / khung, link ảnh) để không phải F5.
 */
export function ConnectionBanner() {
  const queryClient = useQueryClient();
  const [online, setOnline] = useState(() => (typeof navigator === "undefined" ? true : navigator.onLine));
  const [justReconnected, setJustReconnected] = useState(false);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    const goOffline = () => {
      setOnline(false);
      setJustReconnected(false);
    };
    const goOnline = () => {
      setOnline(true);
      setJustReconnected(true);
      void queryClient.invalidateQueries();
      if (timer.current) clearTimeout(timer.current);
      timer.current = setTimeout(() => setJustReconnected(false), 4000);
    };
    window.addEventListener("offline", goOffline);
    window.addEventListener("online", goOnline);
    return () => {
      window.removeEventListener("offline", goOffline);
      window.removeEventListener("online", goOnline);
      if (timer.current) clearTimeout(timer.current);
    };
  }, [queryClient]);

  if (!online) {
    return (
      <Alert
        banner
        type="error"
        showIcon
        style={{ position: "sticky", top: 0, zIndex: 1000 }}
        message="Mất kết nối mạng"
        description="Thay đổi chưa lưu vẫn còn trên màn hình. Có mạng lại thì bấm lưu lần nữa; dữ liệu sẽ tự tải lại."
      />
    );
  }
  if (justReconnected) {
    return (
      <Alert
        banner
        type="success"
        showIcon
        style={{ position: "sticky", top: 0, zIndex: 1000 }}
        message="Đã kết nối lại. Đang tải lại dữ liệu mới nhất…"
      />
    );
  }
  return null;
}
