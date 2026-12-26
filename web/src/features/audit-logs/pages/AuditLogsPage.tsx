import {
  PageHeader,
  RefreshIcon,
  SearchIcon,
  errorMessage,
  useDebounce,
} from "@crt/shared";
import { Alert, Button, DatePicker, Input, Select, type GetProps, type SelectProps } from "antd";
// Lịch của antd lấy tên tháng, thứ và ngày đầu tuần từ dayjs
import "dayjs/locale/vi";
import { useEffect, useMemo, useState } from "react";

import { AuditLogDrawer } from "../components/AuditLogDrawer";
import { AuditLogTable } from "../components/AuditLogTable";
import { useAuditCatalog, useAuditLogList } from "../hooks/useAuditLogs";
import { ACTOR_TYPES, RESULTS } from "../lib/labels";
import type { AuditActorType, AuditLog, AuditLogFilters, AuditResult } from "../types";

type DateRange = GetProps<typeof DatePicker.RangePicker>["value"];

const PAGE_SIZES = [20, 50, 100];
const ISO_WITH_OFFSET = "YYYY-MM-DDTHH:mm:ss.SSSZ";

const resultOptions = Object.entries(RESULTS).map(([value, { label }]) => ({ value, label }));
const actorTypeOptions = Object.entries(ACTOR_TYPES).map(([value, { label }]) => ({
  value,
  label,
}));

export function AuditLogsPage() {
  const [searchInput, setSearchInput] = useState("");
  const debouncedQuery = useDebounce(searchInput.trim(), 350);
  // Xoá ô tìm kiếm thì áp dụng ngay, không chờ
  const query = searchInput.trim() ? debouncedQuery : "";
  const [category, setCategory] = useState<string>();
  const [action, setAction] = useState<string>();
  const [result, setResult] = useState<AuditResult>();
  const [actorType, setActorType] = useState<AuditActorType>();
  const [dateRange, setDateRange] = useState<DateRange>(null);
  const [pageSize, setPageSize] = useState(PAGE_SIZES[0]);
  const [selected, setSelected] = useState<AuditLog | null>(null);

  const filters: AuditLogFilters = {
    q: query || undefined,
    category,
    action,
    result,
    actor_type: actorType,
    date_from: dateRange?.[0]?.startOf("day").format(ISO_WITH_OFFSET),
    // Lấy trọn ngày cuối
    date_to: dateRange?.[1]?.endOf("day").format(ISO_WITH_OFFSET),
  };
  const hasFilters = Boolean(searchInput) || Object.values(filters).some(Boolean);

  // Số trang gắn với bộ lọc đang dùng: đổi bất kỳ bộ lọc nào thì tự về trang 1 (không gửi thừa
  // 1 request với trang cũ).
  const filterKey = JSON.stringify([filters, pageSize]);
  const [paging, setPaging] = useState({ filterKey, page: 1 });
  const page = paging.filterKey === filterKey ? paging.page : 1;
  if (paging.filterKey !== filterKey) setPaging({ filterKey, page: 1 });

  const list = useAuditLogList({ ...filters, page, page_size: pageSize });
  const catalog = useAuditCatalog();
  const data = list.data;

  // Trang vượt quá (dữ liệu ít đi so với lúc mở): lùi về trang cuối
  const maxPage = data ? Math.max(1, Math.ceil(data.total / pageSize)) : null;
  useEffect(() => {
    if (!list.isPlaceholderData && maxPage !== null && page > maxPage) {
      setPaging({ filterKey, page: maxPage });
    }
  }, [list.isPlaceholderData, maxPage, page, filterKey]);

  const actionOptions = useMemo<SelectProps["options"]>(() => {
    const categories = catalog.data?.categories ?? [];
    const actions = catalog.data?.actions ?? [];
    if (category) return actions.filter((item) => item.category === category);
    return categories.map((group) => ({
      label: group.label,
      options: actions.filter((item) => item.category === group.value),
    }));
  }, [catalog.data, category]);

  const changeCategory = (value?: string) => {
    setCategory(value);
    // Hành động đang chọn không thuộc nhóm mới thì bỏ
    const current = catalog.data?.actions.find((item) => item.value === action);
    if (value && current?.category !== value) setAction(undefined);
  };

  const clearFilters = () => {
    setSearchInput("");
    setCategory(undefined);
    setAction(undefined);
    setResult(undefined);
    setActorType(undefined);
    setDateRange(null);
  };

  const refresh = () => {
    void list.refetch();
    if (catalog.isError) void catalog.refetch();
  };

  return (
    <>
      <PageHeader
        title="Nhật ký hoạt động"
        subtitle="Ai đã làm gì, trên cái gì, lúc nào, thành công hay thất bại"
        extra={
          <Button
            size="large"
            icon={<RefreshIcon size={18} />}
            loading={list.isFetching}
            onClick={refresh}
          >
            Tải lại
          </Button>
        }
      />

      <section className="crt-card" style={{ marginTop: 16 }}>
        <div className="crt-toolbar">
          <Input
            allowClear
            maxLength={100}
            value={searchInput}
            prefix={<SearchIcon size={16} className="crt-muted" />}
            placeholder="Tìm nội dung, tài khoản, đối tượng, dự án…"
            style={{ width: 320 }}
            onChange={(event) => setSearchInput(event.target.value)}
          />
          <Select
            allowClear
            showSearch
            optionFilterProp="label"
            placeholder="Tất cả nhóm"
            style={{ width: 160 }}
            loading={catalog.isLoading}
            options={catalog.data?.categories}
            value={category}
            onChange={changeCategory}
          />
          <Select
            allowClear
            showSearch
            optionFilterProp="label"
            placeholder="Tất cả hành động"
            style={{ width: 230 }}
            loading={catalog.isLoading}
            options={actionOptions}
            value={action}
            onChange={(value?: string) => setAction(value)}
          />
          <Select
            allowClear
            placeholder="Tất cả kết quả"
            style={{ width: 160 }}
            options={resultOptions}
            value={result}
            onChange={(value?: AuditResult) => setResult(value)}
          />
          <Select
            allowClear
            placeholder="Tất cả loại tài khoản"
            style={{ width: 200 }}
            options={actorTypeOptions}
            value={actorType}
            onChange={(value?: AuditActorType) => setActorType(value)}
          />
          <DatePicker.RangePicker
            allowEmpty={[true, true]}
            format="DD/MM/YYYY"
            placeholder={["Từ ngày", "Đến ngày"]}
            style={{ width: 260 }}
            value={dateRange}
            onChange={(value) => setDateRange(value)}
          />
          <Button disabled={!hasFilters} onClick={clearFilters}>
            Xoá lọc
          </Button>
        </div>

        {list.isError && (
          <Alert
            type="error"
            showIcon
            message={errorMessage(list.error)}
            action={<Button onClick={refresh}>Thử lại</Button>}
            style={{ margin: 16 }}
          />
        )}
        {catalog.isError && !list.isError && (
          <Alert
            type="warning"
            showIcon
            message={`Chưa tải được danh sách nhóm và hành động để lọc. ${errorMessage(catalog.error)}`}
            action={<Button onClick={() => void catalog.refetch()}>Thử lại</Button>}
            style={{ margin: 16 }}
          />
        )}

        <AuditLogTable
          logs={data?.items ?? []}
          loading={list.isFetching}
          firstIndex={data ? (data.page - 1) * data.page_size + 1 : 1}
          emptyText={
            list.isError
              ? "Không tải được nhật ký"
              : list.isLoading
                ? "Đang tải…"
                : hasFilters
                  ? "Không có hoạt động nào khớp bộ lọc"
                  : "Chưa có hoạt động nào"
          }
          pagination={{
            current: page,
            pageSize,
            total: data?.total ?? 0,
            pageSizeOptions: PAGE_SIZES,
            showSizeChanger: true,
            showTotal: (total) => `Tổng ${total.toLocaleString("vi-VN")} dòng`,
            onChange: (nextPage, nextSize) => {
              if (nextSize !== pageSize) setPageSize(nextSize);
              else setPaging({ filterKey, page: nextPage });
            },
          }}
          onOpen={setSelected}
        />
      </section>

      <AuditLogDrawer log={selected} onClose={() => setSelected(null)} />
    </>
  );
}
