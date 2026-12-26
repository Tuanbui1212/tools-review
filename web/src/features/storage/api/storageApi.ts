import { http } from "@crt/shared";

export interface DriveStatus {
  state: "connected" | "expired" | "error" | "not_connected" | "not_configured";
  /** web: admin liên kết tại trang này; env: token cũ trong file .env */
  source: "web" | "env" | null;
  account_email: string | null;
  connected_at: string | null;
  connected_by: string | null;
  storage_used: number | null;
  storage_limit: number | null;
  message: string | null;
}

export const storageApi = {
  driveStatus: () => http.get<DriveStatus>("/v1/storage/google-drive"),
  connectDrive: () => http.post<{ auth_url: string }>("/v1/storage/google-drive/connect"),
};
