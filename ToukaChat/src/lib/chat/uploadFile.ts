import { fetchTouka, getActiveProxyUrl } from "@/lib/connections";
import { getResponseErrorCode, ToukaApiError } from "@/lib/error_handler";
import type { ChatAttachment } from "./attachment";

/**
 * 送出時才存選好的文件，回能放進對話紀錄的附件；其他附件原樣回。這時對話已經綁好要回答的靈魂，存給誰由後端照它決定。
 * 檔名留著原本的：存下的會把中文換成底線、同名的接序號，實際的名稱在 `relpath`。
 * 走 fetchTouka（Fetch SSOT＋自動帶 Auth），以 FormData multipart 傳送（瀏覽器自帶 boundary）。
 */
export async function storeAttachment(attachment: ChatAttachment | null, sessionId: string): Promise<ChatAttachment | null> {
  if (!attachment?.file) return attachment;
  const form = new FormData();
  form.append("file", attachment.file);
  form.append("session_id", sessionId);
  const res = await fetchTouka(getActiveProxyUrl(), "/v1/chat/upload", { method: "POST", body: form });
  if (!res.ok) throw new ToukaApiError(`HTTP ${res.status}`, res.status, await getResponseErrorCode(res));
  const { relpath, mime, size } = (await res.json()) as ChatAttachment;
  return { type: "file_ref", url: "", name: attachment.name, relpath, mime, size };
}
