import { fetchTouka, getActiveProxyUrl } from "@/lib/connections";
import type { ChatAttachment } from "./attachment";

/** 後端 POST /v1/chat/upload 的回傳（對齊 upload_service.save_upload）。 */
interface UploadedFile {
  filename: string;
  relpath: string;
  mime: string;
  size: number;
}

/**
 * 上傳非圖片文件到後端，回 {filename, relpath, mime, size}。存給誰由後端照對話綁的靈魂決定；
 * `model` 只給後端沒有的對話（無痕）用。
 * 走 fetchTouka（Fetch SSOT＋自動帶 Auth），以 FormData multipart 傳送（瀏覽器自帶 boundary）。
 */
async function uploadChatFile(file: File, sessionId: string, model: string): Promise<UploadedFile> {
  const form = new FormData();
  form.append("file", file);
  form.append("session_id", sessionId);
  form.append("model", model);
  const res = await fetchTouka(getActiveProxyUrl(), "/v1/chat/upload", { method: "POST", body: form });
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return (await res.json()) as UploadedFile;
}

/** 送出時才存選好的文件：對話這時已經綁好要回答的靈魂。其他附件原樣回。 */
export async function storeAttachment(attachment: ChatAttachment | null, sessionId: string, model: string) {
  if (!attachment?.file) return attachment;
  const { filename, ...saved } = await uploadChatFile(attachment.file, sessionId, model);
  return { type: "file_ref", url: "", name: filename, ...saved };
}
