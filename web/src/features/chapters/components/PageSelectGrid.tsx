import { imageSkeleton } from "@crt/shared";
import { Checkbox, Image, Tag } from "antd";

import type { CSSProperties } from "react";

import { BROKEN_IMAGE, useMediaImage } from "../hooks/useMediaImage";
import type { ChapterPage } from "../types";

interface PageSelectGridProps {
  pages: ChapterPage[];
  selected: ReadonlySet<number>;
  onChange: (next: Set<number>) => void;
  disabled?: boolean;
  /** Làm mờ ảnh không được chọn (màn hình tư liệu con). */
  dimUnselected?: boolean;
}

/** Ô "Chọn tất cả" kèm số ảnh đang chọn. */
export function SelectAllCheckbox({ pages, selected, onChange, disabled }: PageSelectGridProps) {
  const count = pages.filter((p) => selected.has(p.id)).length;
  return (
    <Checkbox
      checked={pages.length > 0 && count === pages.length}
      indeterminate={count > 0 && count < pages.length}
      disabled={disabled || pages.length === 0}
      onChange={(e) => onChange(new Set(e.target.checked ? pages.map((p) => p.id) : []))}
    >
      Chọn tất cả ({count}/{pages.length} ảnh)
    </Checkbox>
  );
}

/** Lưới ảnh để chọn: bấm vào ảnh để thêm / bỏ, nút "Phóng to" để xem lớn. */
export function PageSelectGrid({
  pages,
  selected,
  onChange,
  disabled,
  dimUnselected,
}: PageSelectGridProps) {
  const toggle = (id: number) => {
    if (disabled) return;
    const next = new Set(selected);
    if (!next.delete(id)) next.add(id);
    onChange(next);
  };

  return (
    <div
      style={{
        display: "grid",
        gridTemplateColumns: "repeat(auto-fill, minmax(170px, 1fr))",
        gap: 16,
      }}
    >
      {pages.map((page) => {
        const isSelected = selected.has(page.id);
        return (
          <div
            key={page.id}
            role="checkbox"
            aria-checked={isSelected}
            aria-label={`Trang ${page.page_number}`}
            aria-disabled={disabled}
            tabIndex={0}
            onClick={() => toggle(page.id)}
            onKeyDown={(e) => {
              if (e.target === e.currentTarget && (e.key === " " || e.key === "Enter")) {
                e.preventDefault();
                toggle(page.id);
              }
            }}
            style={{
              position: "relative",
              padding: 10,
              borderRadius: 10,
              cursor: disabled ? "default" : "pointer",
              background: "var(--crt-surface)",
              border: `2px solid ${isSelected ? "var(--crt-green)" : "var(--crt-border)"}`,
              opacity: dimUnselected && !isSelected ? 0.35 : 1,
              transition: "opacity 0.15s, border-color 0.15s",
            }}
          >
            <PageImage
              src={page.file_url}
              alt={page.original_filename}
              draggable={false}
              style={{
                width: "100%",
                height: 200,
                objectFit: "contain",
                background: "var(--crt-image-bg)",
                borderRadius: 6,
                display: "block",
              }}
            />
            <Checkbox
              checked={isSelected}
              disabled={disabled}
              tabIndex={-1}
              style={{ position: "absolute", top: 16, right: 18, pointerEvents: "none" }}
            />
            <Tag color="green" style={{ position: "absolute", top: 16, left: 16, margin: 0 }}>
              {page.page_number}
            </Tag>
            <div
              style={{
                display: "flex",
                alignItems: "center",
                justifyContent: "space-between",
                gap: 8,
                marginTop: 8,
                fontSize: 12,
              }}
            >
              <span
                title={page.original_filename}
                style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}
              >
                {page.original_filename}
              </span>
              {/* Chặn nổi bọt: phóng to ảnh không làm đổi lựa chọn */}
              <span onClick={(e) => e.stopPropagation()} onKeyDown={(e) => e.stopPropagation()}>
                <Image
                  src={page.file_url}
                  alt={`Phóng to trang ${page.page_number}`}
                  width={28}
                  height={28}
                  style={{ objectFit: "cover", borderRadius: 4, cursor: "zoom-in" }}
                  placeholder={imageSkeleton}
                  preview={{ mask: "🔍" }}
                />
              </span>
            </div>
          </div>
        );
      })}
    </div>
  );
}

/** Ảnh trang có khung chờ khi đang tải, báo lỗi khi không tải được. */
function PageImage({ src, ...props }: { src: string; alt: string; draggable: boolean; style: CSSProperties }) {
  const image = useMediaImage(src);
  return (
    <img
      {...props}
      className={image.loading ? "crt-img-loading" : undefined}
      src={image.failed ? BROKEN_IMAGE : image.src}
      onLoad={image.failed ? undefined : image.onLoad} // ảnh thay thế "Lỗi" không tính là tải xong
      onError={image.onError}
      loading="lazy"
    />
  );
}
