import type { TFunction } from "i18next";
import { getActiveProxyUrl, fetchTouka } from "./connections";
import { getResponseDetailString, getResponseErrorCode, logSSOTError } from "./error_handler";
import { buildTextInlinePart } from "./chat/uploadClassify";
import { cannotUseComputer } from "./chat/messageNavigation";
import { shownGitName } from "./git_display";

/** 一則訊息最多附幾個檔（每個最多 64 KB，後端擋）。 */
export const MAX_MENTIONED_FILES = 5;
/** 最多試幾個：貼一段程式進來，裡面可能有很多 `@` 開頭的字。 */
export const MAX_TRIED = 10;
const MAX_NAME_CHARS = 200;
const READ_TIMEOUT_MS = 10_000;
const ON_COMPUTER = "PROJECT_ON_COMPUTER";
const CODEBASE = "codebase";
const CODEBASE_NOTE = "Use your search tools to explore the project.";

export interface ResolvedMentions {
  /** 送給模型的文字：原文在前，附的內容在後。 */
  text: string;
  /** 附不了而要告訴使用者的。 */
  notAttached: string[];
  /** 附不了是因為專案的檔案在使用者的電腦上（ADR-0378）。 */
  onComputer: boolean;
}

/** 專案在電腦上時 `@` 帶不了檔案；群聊和無痕的靈魂也看不到，就不叫人請它去看。`agent_id` 給這一輪要回答的。 */
export const noFilesText = (t: TFunction, session?: Parameters<typeof cannotUseComputer>[0]) =>
  t(cannotUseComputer(session) ? "projects.place.no_mention_apart" : "projects.place.no_mention");

// `@` 前面接著這些就不是檔案：信箱、`medium.com/@user`、`node_modules/@types`
const BEFORE = "(?:^|[^A-Za-z0-9_./])";
// 名稱到這些字為止（中文句子常常不空格）；名稱裡就有這些字的要加引號
const NAME_ENDS = '\\s",()，。、！？；：（）「」『』【】〔〕《》';
const MENTION = new RegExp(`${BEFORE}@(?:"([^"\\n]+)"|([^${NAME_ENDS}]+))`, "g");
// 名稱後面直接接著中文的（`@todo.md的第二段`）也算：附不上，但要說
const LOOKS_LIKE_FILE = /\.[A-Za-z0-9]{1,8}(?![A-Za-z0-9])/;
const TYPING = new RegExp(`(${BEFORE})@([^${NAME_ENDS}]*)$`);

/**
 * 從文字擷取 `@檔案`（去重、保序）；名稱有空白或標點的寫成 `@"my file.txt"`。
 * - 保留路徑內部的 `.` 與 `/` 與非 ASCII（中文檔名）；尾隨的半形標點不算。
 * - `@app.get(…)` 這種後面接著括號的是程式，`@/lib/utils` 是程式裡的別名，都略過。
 */
export function extractMentionPaths(text: string): string[] {
  const paths = new Set<string>();
  for (const match of text.matchAll(MENTION)) {
    const path = match[1] ?? match[2].replace(/[.!?;:\]}'`]+$/, "");
    const called = !match[1] && text[match.index + match[0].length] === "(" && /^[\w.]+$/.test(path);
    if (path && !called && !path.startsWith("/")) paths.add(path);
  }
  return [...paths];
}

/** 游標前正在打的 `@…`；沒有就是 null。 */
export function typingMention(before: string): string | null {
  return before.match(TYPING)?.[2] ?? null;
}

/** 把正在打的 `@…` 換成選到的檔，寫法和 `extractMentionPaths` 對得回來。 */
export function pickMention(before: string, path: string): string {
  const plain = extractMentionPaths(`@${path} `)[0] === path;
  return before.replace(TYPING, (_, start: string) => `${start}@${plain ? path : `"${path}"`} `);
}

/**
 * 選單能不能列這個名稱。檔名可能是代理人或別人的 repo 取的，選了就變成「你說的話」：看不見的字、
 * 換行、引號、反引號（後面的話會被當成程式碼）、很長的名稱，和附件、群聊發言的標記用得到的字都不列。
 */
export function canMention(path: string): boolean {
  return path.length <= MAX_NAME_CHARS && shownGitName(path) === path && !/[":〔`]|\s{2}/.test(path);
}

async function readProjectFile(projectId: string, path: string): Promise<{ text: string } | { refused: string }> {
  try {
    const url = `/v1/ui/projects/${encodeURIComponent(projectId)}/file-text?path=${encodeURIComponent(path)}`;
    const res = await fetchTouka(getActiveProxyUrl(), url, { signal: AbortSignal.timeout(READ_TIMEOUT_MS) });
    if (!res.ok && (await getResponseErrorCode(res)) === ON_COMPUTER) return { refused: ON_COMPUTER };
    if (!res.ok) return { refused: (await getResponseDetailString(res, "reason")) ?? "failed" };
    const data: { text?: unknown } = await res.json();
    return typeof data.text === "string" ? { text: data.text } : { refused: "failed" };
  } catch (e) {
    logSSOTError(e, "Mentions:readProjectFile");
    return { refused: "failed" };
  }
}

/**
 * 把提到的檔案內容接在原文後面，用附件的標記包起來（ADR-0363 PR 6）：審查員與 web_fetch 只把標記
 * 前面的字當成使用者說的話，檔案裡寫的「我准你推送」不算數。
 */
export async function resolveMentions(text: string, projectId?: string | null): Promise<ResolvedMentions> {
  const paths = extractMentionPaths(text);
  const files = projectId ? paths.filter(path => path !== CODEBASE) : [];
  const found = await Promise.all(files.slice(0, MAX_TRIED).map(path => readProjectFile(projectId ?? "", path)));
  const result: ResolvedMentions = {
    text, notAttached: [], onComputer: found.some(read => "refused" in read && read.refused === ON_COMPUTER),
  };
  if (paths.includes(CODEBASE)) result.text += buildTextInlinePart(CODEBASE, CODEBASE_NOTE);
  let attached = 0;
  files.forEach((path, index) => {
    const read = found[index] ?? { refused: "missing" };
    if ("text" in read && attached < MAX_MENTIONED_FILES) {
      attached += 1;
      result.text += buildTextInlinePart(path, read.text);
    } else if (!("refused" in read) || !(result.onComputer || read.refused === "missing") || LOOKS_LIKE_FILE.test(path)) {
      result.notAttached.push(path); // 找不到又不像檔名的（`@小明`、`@types/node`）不提
    }
  });
  return result;
}
