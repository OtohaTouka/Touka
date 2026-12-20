import { getActiveProxyUrl, fetchTouka } from "./connections";
import { logSSOTError } from "./error_handler";
import { buildTextInlinePart } from "./chat/uploadClassify";

/** 一則訊息最多附幾個檔（每個最多 64 KB，後端擋）。 */
export const MAX_MENTIONED_FILES = 5;
const CODEBASE = "codebase";
const CODEBASE_NOTE = "Use your search tools to explore the project.";

export interface ResolvedMentions {
  /** 送給模型的文字：原文在前，附的內容在後。 */
  text: string;
  attached: string[];
  /** 看起來是檔名、但附不了的（找不到、太大、不是文字檔、不能看）。 */
  notAttached: string[];
}

// 名稱到空白或全形標點為止（中文句子常常不空格）；名稱裡就有這些字的要加引號
const NAME_ENDS = '\\s"，。、！？；：';
const MENTION = new RegExp(`(?:^|[^A-Za-z0-9_.])@(?:"([^"\\n]+)"|([^${NAME_ENDS}]+))`, "g");
const NEEDS_QUOTES = new RegExp(`[${NAME_ENDS}]`);

/**
 * 從文字擷取 `@檔案`（去重、保序）；名稱有空白的寫成 `@"my file.txt"`。
 * - 保留路徑內部的 `.` 與 `/` 與非 ASCII（中文檔名）；信箱（前面接著英數字）不算。
 * - 去除尾隨的半形標點與右括號：`(@config.json).` 是 `config.json`。
 */
export function extractMentionPaths(text: string): string[] {
  const paths = new Set<string>();
  for (const match of text.matchAll(MENTION)) {
    const path = match[1] ?? match[2].replace(/[.,!?;:)\]}'`）】』」]+$/u, "");
    if (path) paths.add(path);
  }
  return [...paths];
}

/** 選單插進輸入框的寫法，和 `extractMentionPaths` 對得回來。 */
export function mentionOf(path: string): string {
  return NEEDS_QUOTES.test(path) ? `@"${path}"` : `@${path}`;
}

async function readProjectFile(projectId: string, path: string): Promise<string | null> {
  try {
    const url = `/v1/ui/projects/${encodeURIComponent(projectId)}/file-text?path=${encodeURIComponent(path)}`;
    const res = await fetchTouka(getActiveProxyUrl(), url);
    if (!res.ok) return null;
    const data: { text?: unknown } = await res.json();
    return typeof data.text === "string" ? data.text : null;
  } catch (e) {
    logSSOTError(e, "Mentions:readProjectFile");
    return null;
  }
}

/**
 * 把提到的檔案內容接在原文後面，用附件的標記包起來（ADR-0363 PR 6）：審查員與 web_fetch 只把標記
 * 前面的字當成使用者說的話，檔案裡寫的「我准你推送」不算數。
 */
export async function resolveMentions(text: string, projectId?: string | null): Promise<ResolvedMentions> {
  const result: ResolvedMentions = { text, attached: [], notAttached: [] };
  for (const path of extractMentionPaths(text)) {
    if (path === CODEBASE) {
      result.text += buildTextInlinePart(CODEBASE, CODEBASE_NOTE);
      continue;
    }
    if (!projectId) continue;
    const content = result.attached.length < MAX_MENTIONED_FILES ? await readProjectFile(projectId, path) : null;
    if (content !== null) {
      result.attached.push(path);
      result.text += buildTextInlinePart(path, content);
    } else if (/[./]/.test(path)) { // 「@小明」這類不是檔名，不用說附不了
      result.notAttached.push(path);
    }
  }
  return result;
}
