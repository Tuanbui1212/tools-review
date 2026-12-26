import { HealthStatus, PageHeader } from "@crt/shared";

export function SystemStatusPage() {
  return (
    <>
      <PageHeader
        title="Trạng thái hệ thống"
        subtitle="Tình trạng Main và các dịch vụ phía sau"
      />
      <HealthStatus />
    </>
  );
}
