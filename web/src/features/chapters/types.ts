export type ChapterStatus = "draft" | "ready" | "processing" | "completed" | "error";

export interface Chapter {
  id: number;
  project_id: number;
  chapter_number: number;
  title: string | null;
  status: ChapterStatus;
  total_pages: number;
  created_by_id: number | null;
  created_at: string;
  updated_at: string;
}

export interface ChapterPage {
  id: number;
  chapter_id: number;
  page_number: number;
  original_filename: string;
  file_size_bytes: number;
  width: number;
  height: number;
  mime_type: string;
  file_hash: string;
  is_duplicate_hash: boolean;
  /** Kết quả cắt khung lần gần nhất: null (chưa cắt) | "ok" | "error" */
  panel_status?: "ok" | "error" | null;
  panel_error?: string | null;
  file_url: string;
  created_at: string;
}

export interface ChapterCreatePayload {
  chapter_number: number;
  title?: string | null;
}

export interface ChapterUpdatePayload {
  chapter_number?: number;
  title?: string | null;
  status?: ChapterStatus;
}

export interface ChapterReorderPayload {
  page_ids: number[];
}

export interface ChapterListResponse {
  items: Chapter[];
  total: number;
}

export const CHAPTER_STATUS_CONFIG: Record<
  ChapterStatus,
  { label: string; color: string }
> = {
  draft: { label: "Bản nháp (chưa có ảnh)", color: "default" },
  ready: { label: "Sẵn sàng xử lý", color: "success" },
  processing: { label: "Đang chạy Pipeline", color: "processing" },
  completed: { label: "Đã hoàn thành", color: "purple" },
  error: { label: "Lỗi xử lý", color: "error" },
};

export interface ChapterPanel {
  id: number;
  chapter_id: number;
  chapter_page_id: number;
  panel_number: number;
  panel_index_in_page: number;
  bbox_x: number;
  bbox_y: number;
  bbox_width: number;
  bbox_height: number;
  is_full_page: boolean;
  source?: "ai" | "manual";
  polygon_points?: [number, number][] | null;
  image_path?: string | null;
  image_url?: string | null;
  google_drive_file_id?: string | null;
  /** Kết quả OCR lời thoại lần gần nhất: null (chưa đọc) | "ok" | "error" */
  ocr_status?: "ok" | "error" | null;
  ocr_error?: string | null;
  created_at: string;
  updated_at: string;
}

export interface PagePanelItem {
  id?: number;
  panel_index_in_page: number;
  bbox_x: number;
  bbox_y: number;
  bbox_width: number;
  bbox_height: number;
  is_full_page?: boolean;
  source?: "ai" | "manual";
  polygon_points?: [number, number][] | null;
}

export interface PipelineTask {
  id: number;
  task_id: string;
  project_id: number;
  chapter_id: number | null;
  task_type: string;
  queue_name: string;
  status: "pending" | "processing" | "completed" | "error" | "cancelled";
  progress: number;
  stage_message?: string | null;
  result?: any;
  error_message?: string | null;
  /** Task gốc, khi task này do BT-04 tự chạy lại. */
  retry_of?: number | null;
  finished_at?: string | null;
  updated_at?: string;
}

/** Kết quả 1 trang gửi kèm tiến độ khi đang cắt cả chapter (bản xem trước, chưa lưu DB). */
export interface LivePageResult {
  page_id: number;
  page_number: number;
  status: "ok" | "error";
  panel_count?: number;
  /** [x, y, w, h] theo pixel ảnh trang */
  boxes?: [number, number, number, number][];
  error?: string;
}

/** Kết quả OCR 1 khung gửi kèm tiến độ khi đang đọc cả chapter (bản xem trước, chưa lưu DB). */
export interface LivePanelResult {
  panel_id: number;
  page_id: number;
  status: "ok" | "error";
  dialogue_count?: number;
  dialogues?: PanelDialogueItem[];
  error?: string;
}

export type DialogueKind = "speech" | "thought" | "narration" | "sfx";

export interface PanelDialogue {
  id: number;
  chapter_id: number;
  chapter_page_id: number;
  chapter_panel_id: number;
  dialogue_order: number;
  bbox_x: number;
  bbox_y: number;
  bbox_width: number;
  bbox_height: number;
  polygon_points?: [number, number][] | null;
  kind: DialogueKind;
  source_text: string;
  clean_text: string;
  ocr_confidence: number;
  ocr_engine: string;
  created_at: string;
  updated_at: string;
}

export interface PanelDialogueItem {
  id?: number;
  dialogue_order: number;
  bbox_x: number;
  bbox_y: number;
  bbox_width: number;
  bbox_height: number;
  polygon_points?: [number, number][] | null;
  kind: DialogueKind;
  clean_text: string;
  source_text?: string;
  ocr_confidence?: number;
  ocr_engine?: string;
}

export interface DialogueExtractOptions {
  ocr_engine?: "auto" | "vietocr" | "tesseract";
  detect_sfx?: boolean;
  apply_glossary?: boolean;
  /** Chỉ đọc lại các khung này (vd. các khung lỗi) */
  panel_ids?: number[];
}

export interface ProjectGlossary {
  id: number;
  project_id: number;
  term_source: string;
  term_target: string;
  category: "character" | "skill" | "location" | "general";
  created_at: string;
  updated_at: string;
}


