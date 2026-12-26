import { errorMessage, PageHeader } from "@crt/shared";
import { useMutation, useQuery } from "@tanstack/react-query";
import { Alert, Button, Card, Descriptions, Progress, Space, Spin, Tag } from "antd";
import { useEffect } from "react";
import { useSearchParams } from "react-router-dom";

import { storageApi, type DriveStatus } from "../api/storageApi";

const STATE_TAGS: Record<DriveStatus["state"], { color: string; label: string }> = {
  connected: { color: "success", label: "Đang hoạt động" },
  expired: { color: "error", label: "Hết hạn đăng nhập" },
  error: { color: "warning", label: "Chưa kiểm tra được" },
  not_connected: { color: "default", label: "Chưa liên kết" },
  not_configured: { color: "error", label: "Chưa cấu hình" },
};

// Main chỉ gửi mã lỗi qua URL; nội dung hiển thị nằm ở đây (không in chữ lấy từ URL).
const CONNECT_ERRORS: Record<string, string> = {
  oauth_denied: "Bạn đã huỷ đăng nhập Google hoặc không cho phép truy cập.",
  oauth_state_invalid: "Phiên liên kết đã hết hạn (10 phút). Hãy bấm liên kết lại.",
  drive_scope_missing:
    "Chưa cho phép truy cập Google Drive. Liên kết lại và chọn đủ các quyền Google hỏi.",
  drive_wrong_account:
    "Tài khoản Google này không chứa ảnh của các chapter đang có. Hãy chọn đúng tài khoản đã dùng trước đây.",
  google_unreachable: "Không kết nối được Google. Kiểm tra mạng rồi thử lại.",
  forbidden: "Tài khoản của bạn không còn quyền admin.",
};

function formatBytes(bytes: number): string {
  const gb = bytes / 1024 ** 3;
  return gb >= 1024 ? `${(gb / 1024).toFixed(2)} TB` : `${gb.toFixed(1)} GB`;
}

export function StoragePage() {
  const [params, setParams] = useSearchParams();
  const result = params.get("drive");
  const errorCode = params.get("code") ?? "";

  const query = useQuery({
    queryKey: ["storage", "google-drive"],
    queryFn: storageApi.driveStatus,
    refetchOnMount: "always",
  });
  const connect = useMutation({
    mutationFn: storageApi.connectDrive,
    onSuccess: ({ auth_url }) => window.location.assign(auth_url),
  });

  // Bấm Back từ trang Google: trình duyệt khôi phục trang cũ, nút phải bấm lại được
  const { reset } = connect;
  useEffect(() => {
    const onPageShow = (event: PageTransitionEvent) => {
      if (event.persisted) reset();
    };
    window.addEventListener("pageshow", onPageShow);
    return () => window.removeEventListener("pageshow", onPageShow);
  }, [reset]);

  const status = query.data;
  const tag = status && STATE_TAGS[status.state];
  const hasAccount = Boolean(status?.source);
  const closeResult = () => setParams({}, { replace: true });

  return (
    <>
      <PageHeader
        title="Kho lưu trữ"
        subtitle="Tài khoản Google Drive dùng để lưu ảnh truyện cho cả hệ thống"
      />
      <Space direction="vertical" size={16} style={{ width: "100%", maxWidth: 760 }}>
        {result === "connected" && (
          <Alert
            type="success"
            showIcon
            closable
            onClose={closeResult}
            message="Đã liên kết Google Drive"
            description="Worker và batch tự dùng tài khoản này trong khoảng 30 giây."
          />
        )}
        {result === "error" && (
          <Alert
            type="error"
            showIcon
            closable
            onClose={closeResult}
            message="Chưa liên kết được Google Drive"
            description={CONNECT_ERRORS[errorCode] ?? "Google từ chối đăng nhập. Hãy thử lại."}
          />
        )}
        {query.isError && (
          <Alert
            type="error"
            showIcon
            message={errorMessage(query.error)}
            action={<Button onClick={() => query.refetch()}>Thử lại</Button>}
          />
        )}
        {connect.isError && <Alert type="error" showIcon message={errorMessage(connect.error)} />}

        <Card title="Google Drive" extra={tag && <Tag color={tag.color}>{tag.label}</Tag>}>
          {query.isLoading && <Spin />}
          {status && (
            <Space direction="vertical" size={16} style={{ width: "100%" }}>
              {status.message && (
                <Alert
                  type={status.state === "error" ? "warning" : "error"}
                  showIcon
                  message={status.message}
                />
              )}
              {hasAccount && (
                <Descriptions column={1} size="small">
                  <Descriptions.Item label="Tài khoản">
                    {status.account_email ?? "Không rõ"}
                  </Descriptions.Item>
                  {status.source === "web" ? (
                    <Descriptions.Item label="Liên kết lúc">
                      {status.connected_at
                        ? new Date(status.connected_at).toLocaleString("vi-VN")
                        : "Không rõ"}
                      {status.connected_by && ` bởi ${status.connected_by}`}
                    </Descriptions.Item>
                  ) : (
                    <Descriptions.Item label="Nguồn">File .env (chưa liên kết trên Web)</Descriptions.Item>
                  )}
                  {status.storage_used !== null && (
                    <Descriptions.Item label="Dung lượng">
                      <div style={{ width: "100%", maxWidth: 320 }}>
                        {formatBytes(status.storage_used)}
                        {status.storage_limit !== null && ` / ${formatBytes(status.storage_limit)}`}
                        {status.storage_limit !== null && (
                          <Progress
                            percent={Math.round((status.storage_used / status.storage_limit) * 100)}
                            size="small"
                          />
                        )}
                      </div>
                    </Descriptions.Item>
                  )}
                </Descriptions>
              )}
              <Space wrap>
                <Button
                  type="primary"
                  loading={connect.isPending || connect.isSuccess}
                  disabled={status.state === "not_configured"}
                  onClick={() => connect.mutate()}
                >
                  {hasAccount ? "Liên kết lại Google Drive" : "Liên kết Google Drive"}
                </Button>
                <Button loading={query.isFetching} onClick={() => query.refetch()}>
                  Kiểm tra lại
                </Button>
              </Space>
            </Space>
          )}
        </Card>
      </Space>
    </>
  );
}
