export type ChapterStatus = "draft" | "ready" | "processing" | "completed" | "error";

export interface Chapter {
  id: number;
  project_id: number;
  /** null: tư liệu cha (chapter); có giá trị: tư liệu con */
  parent_id: number | null;
  /** Mã hiển thị: cha "1", con "1-C001" */
  display_id: string;
  chapter_number: number;
  title: string | null;
  status: ChapterStatus;
  total_pages: number;
  created_by_id: number | null;
  confirmed_at: string | null;
  created_at: string;
  updated_at: string;
}

/** Tư liệu con đang ở bước nào. Thêm bước mới: thêm ở đây và ở material_service._stage của Main. */
export type MaterialStage =
  | "draft"
  | "ready"
  | "cutting_panels"
  | "panels_error"
  | "panels_done"
  | "reading_dialogues"
  | "dialogues_error"
  | "dialogues_partial"
  | "dialogues_done"
  | "detecting_characters"
  | "characters_error"
  | "characters_partial"
  | "characters_done"
  | "gate_a_approved";

export const MATERIAL_STAGE_CONFIG: Record<MaterialStage, { label: string; color: string }> = {
  draft: { label: "Nháp", color: "default" },
  ready: { label: "Bước 1: Chờ cắt khung", color: "cyan" },
  cutting_panels: { label: "Bước 1: Đang cắt khung", color: "processing" },
  panels_error: { label: "Bước 1: Lỗi cắt khung", color: "error" },
  panels_done: { label: "Bước 1: Đã cắt khung", color: "blue" },
  reading_dialogues: { label: "Bước 2: Đang đọc thoại", color: "processing" },
  dialogues_error: { label: "Bước 2: Lỗi đọc thoại", color: "error" },
  dialogues_partial: { label: "Bước 2: Đọc thoại chưa đủ", color: "warning" },
  dialogues_done: { label: "Bước 2: Đã đọc thoại", color: "blue" },
  detecting_characters: { label: "Bước 3: Đang nhận diện nhân vật", color: "processing" },
  characters_error: { label: "Bước 3: Lỗi nhận diện", color: "error" },
  characters_partial: { label: "Bước 3: Nhận diện chưa đủ", color: "warning" },
  characters_done: { label: "Bước 3: Chờ duyệt", color: "blue" },
  gate_a_approved: { label: "Bước 3: Đã duyệt", color: "success" },
};

/** Tab của bước mà tư liệu con đang đứng, để mở trang là vào đúng bước. */
export type StudioTab = "panels" | "dialogues" | "characters";

export const stageTab = (stage?: MaterialStage): StudioTab => {
  if (!stage || ["draft", "ready", "cutting_panels", "panels_error", "panels_done"].includes(stage))
    return "panels";
  return stage.includes("characters") || stage === "gate_a_approved" ? "characters" : "dialogues";
};

export const isStageRunning = (stage: MaterialStage) =>
  MATERIAL_STAGE_CONFIG[stage]?.color === "processing";

export interface Material extends Chapter {
  stage: MaterialStage;
  /** Đã sang bước đọc thoại: không cắt / sửa khung nữa */
  panels_locked: boolean;
  /** Đã sang bước nhận diện nhân vật: chỉ còn sửa chữ, loại câu thoại */
  dialogues_locked: boolean;
  created_by_name: string | null;
  panel_count: number;
  dialogue_count: number;
}

export interface ChapterListItem extends Chapter {
  materials: Material[];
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
  /** Trang của tư liệu con: lấy từ trang nào của cha */
  source_page_id: number | null;
  /** Mã các tư liệu con đã chốt đang dùng ảnh này (không xoá lẻ được) */
  used_by: string[];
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
  items: ChapterListItem[];
  total: number;
}

export const CHAPTER_STATUS_CONFIG: Record<
  ChapterStatus,
  { label: string; color: string }
> = {
  draft: { label: "Chưa có ảnh", color: "default" },
  ready: { label: "Đã có ảnh", color: "success" },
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
  /** Kết quả nhận diện nhân vật lần gần nhất (M07) */
  character_status?: "ok" | "error" | null;
  character_error?: string | null;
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
  /** Đầu vào của task; panel_ids / page_ids rỗng = mọi khung / mọi trang */
  payload?: { panel_ids?: number[] | null; page_ids?: number[] | null } | null;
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
  /** Người nói (M07). Rỗng và không phải người qua đường là "Chưa rõ" */
  speaker_character_id: number | null;
  speaker_is_extra: boolean;
  speaker_confidence: number | null;
  speaker_assigned_by: "ai" | "user" | null;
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

/** Trang trong lần cắt đang chạy: đang chờ, đang cắt, hoặc đã có kết quả */
export type LivePageStatus = LivePageResult | "waiting" | "cutting";

/** Khung trong lần OCR đang chạy: đang chờ, đang đọc, hoặc đã có kết quả */
export type LivePanelStatus = LivePanelResult | "waiting" | "reading";

/** Một lần nhân vật xuất hiện trong khung (M07); `character_id` rỗng là "Chưa rõ" */
export interface Appearance {
  id: number;
  chapter_id: number;
  chapter_panel_id: number;
  character_id: number | null;
  bbox_x: number;
  bbox_y: number;
  bbox_width: number;
  bbox_height: number;
  detect_confidence: number | null;
  match_confidence: number | null;
  source: "ai" | "user";
  assigned_by: "ai" | "user" | null;
  is_ignored: boolean;
}

/** Vùng nhân vật kèm ảnh khung, đủ để cắt ảnh theo toạ độ */
export interface Face extends Appearance {
  image_url: string;
  panel_width: number;
  panel_height: number;
  panel_number: number;
  material_display_id: string;
}

export type Gender = "unknown" | "male" | "female";

export interface Character {
  id: number;
  project_id: number;
  name: string;
  /** false: tên do máy đặt ("Nhân vật 1") */
  is_named: boolean;
  aliases: string[];
  gender: Gender;
  description: string | null;
  avatar: Face | null;
  appearance_count: number;
  dialogue_count: number;
}

/** Nhân vật `source_id` có vẻ chính là `target_id` */
export interface MergeSuggestion {
  source_id: number;
  target_id: number;
}

export interface CharacterPayload {
  name?: string;
  gender?: Gender;
  description?: string | null;
  aliases?: string[];
  avatar_appearance_id?: number;
}

export interface AppearanceItem {
  id?: number;
  bbox_x: number;
  bbox_y: number;
  bbox_width: number;
  bbox_height: number;
  character_id: number | null;
  is_ignored: boolean;
}

export interface AppearancesAssignPayload {
  appearance_ids: number[];
  action: "assign" | "new" | "ignore" | "restore";
  character_id?: number | null;
  name?: string;
}

export interface SpeakerItem {
  dialogue_id: number;
  character_id: number | null;
  is_extra: boolean;
}

/** Kết quả nhận diện 1 khung gửi kèm tiến độ */
export interface LiveCharacterResult {
  panel_id: number;
  status: "ok" | "error";
  count?: number;
  error?: string;
}

/** 1 lần tải ảnh vào chapter (D089) */
export interface UploadSession {
  id: number;
  chapter_id: number;
  status: "active" | "completed" | "cancelled";
}

export interface UploadFileResult {
  key: string;
  ok: boolean;
  error: string | null;
  invalid: boolean;
}
