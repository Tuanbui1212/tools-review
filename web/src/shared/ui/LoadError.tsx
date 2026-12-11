import { Alert, Button, Space } from "antd";

import { isClientError } from "../lib/http";

/**
 * Lỗi khi tải trang chi tiết (dự án / chapter).
 * - Main trả 4xx: không tồn tại / đã xoá / không còn quyền -> nút quay lại.
 * - Mất mạng, quá giờ, Main lỗi 5xx: KHÔNG nói "không tìm thấy" (sai sự thật) -> nút thử lại.
 */
export function LoadError({
  error,
  notFoundTitle,
  backLabel,
  onBack,
  onRetry,
}: {
  error: unknown;
  notFoundTitle: string;
  backLabel: string;
  onBack: () => void;
  onRetry: () => void;
}) {
  if (isClientError(error) || !error) {
    const revoked = isClientError(error) && (error.status === 403 || error.status === 404);
    return (
      <div style={{ padding: 24 }}>
        <Alert
          type="error"
          showIcon
          message={notFoundTitle}
          description={
            revoked
              ? "Không tồn tại, đã bị xoá, hoặc bạn không còn quyền truy cập (có thể vừa bị xoá khỏi dự án)."
              : isClientError(error)
                ? error.message
                : "Không tồn tại hoặc bạn không có quyền truy cập."
          }
          action={
            <Button type="primary" onClick={onBack}>
              {backLabel}
            </Button>
          }
        />
      </div>
    );
  }
  return (
    <div style={{ padding: 24 }}>
      <Alert
        type="warning"
        showIcon
        message="Không tải được dữ liệu"
        description={
          error instanceof Error && error.message
            ? error.message
            : "Mất kết nối tới máy chủ hoặc máy chủ đang lỗi. Dữ liệu của bạn không bị ảnh hưởng."
        }
        action={
          <Space direction="vertical">
            <Button type="primary" onClick={onRetry}>
              Thử lại
            </Button>
            <Button onClick={onBack}>{backLabel}</Button>
          </Space>
        }
      />
    </div>
  );
}

/**
 * Có nên thay cả trang bằng màn báo lỗi không: chỉ khi Main từ chối (4xx) hoặc chưa có dữ liệu.
 * Lỗi mạng khi tải lại nền mà đã có dữ liệu -> giữ trang (dải "mất kết nối" đã báo).
 */
export function shouldShowLoadError(error: unknown, hasData: boolean): boolean {
  if (!error) return !hasData;
  return isClientError(error) || !hasData;
}
