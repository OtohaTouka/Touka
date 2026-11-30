/**
 * 成品預覽結果（ADR-0339）：框裡回報程式的訊息格式、狀態、換頁判斷與送出內容。純函式。
 *
 * 真正的界線是父層只收「自己開的那個框」送來的訊息（`event.source`）；nonce 只用來分辨同一個框的
 * 不同次渲染，成品程式拿得到它，不是界線。成品可以謊報自己的結果，所以狀態只由問題清單推出來，
 * 不信回報裡自己說的成功。
 */

export type ArtifactCheckKind = 'web' | 'react' | 'mermaid';
export type ArtifactCheckStatus = 'ok' | 'error' | 'unchecked' | 'navigated';

/**
 * 送給後端的一筆（和後端 `ArtifactCheck` 對齊）。請求欄位在合約裡是寬鬆的 `Any`，OpenAPI 不會產生
 * 對應的 schema，所以型別寫在這裡，名字不和合約撞（禁令 51）。
 */
export interface ArtifactRenderReport {
  kind: ArtifactCheckKind;
  title: string;
  status: ArtifactCheckStatus;
  problems: string[];
}

export interface ArtifactRenderReports {
  items: ArtifactRenderReport[];
  /** 另外還有幾個沒列出。 */
  more: number;
}

/** 框裡回報程式和父層之間的訊息標記。 */
export const CHECK_CHANNEL = 'touka-artifact-check';
/** 框裡：load 之後等多久再回報，讓 load 後才跑的程式出的錯也記到。 */
export const REPORT_DELAY_MS = 300;
/** 父層：設好框的內容（或框自己重新載入）之後等回報的上限；過了算「沒能檢查」。 */
export const REPORT_TIMEOUT_MS = 6000;
/**
 * 父層：框 load 的次數比執行的次數多時，等新一次執行的「我在」多久；等不到算換頁。
 * 「我在」是框文件一開始就送的，和回報延遲無關，不必等完整回報。
 */
export const RELOAD_HELLO_WAIT_MS = 1500;
/** 框裡最多記幾則、每則最多幾個字（父層收到時再限一次）。 */
export const MAX_FRAME_PROBLEMS = 10;
export const MAX_FRAME_PROBLEM_CHARS = 500;
/** 同一份框文件最多認幾次執行；一直送新的「我在」就不再理會，算「沒能檢查」。 */
export const MAX_FRAME_RUNS = 20;
/** 每次執行的 run 最長幾個字（回報程式產生的約 10 字）。 */
export const MAX_RUN_CHARS = 32;
/** 送給後端的上限（後端會再驗一次）。 */
export const MAX_SENT_ITEMS = 5;
export const MAX_SENT_PROBLEMS = 3;
export const MAX_TITLE_CHARS = 60;
export const MAX_PROBLEM_CHARS = 120;

/** 每次設框的內容都換一個；只分辨同一個框的不同次渲染。 */
export function newCheckNonce(): string {
  const bytes = new Uint8Array(16);
  crypto.getRandomValues(bytes);
  return Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('');
}

/** 照 code point 截斷（不會把 emoji 切成一半），最後一個字換成「…」；只拆前 max×2 個字元。 */
export function clip(text: string, max: number): string {
  const points = Array.from(text.slice(0, max * 2));
  return points.length <= max && text.length <= max * 2 ? text : points.slice(0, max - 1).join('') + '…';
}

export type FrameMessage =
  | { type: 'hello'; run: string }
  | { type: 'report'; run: string; problems: string[] };

/** 框送來的訊息；不是這個 nonce、格式不對就回 null。`run` 是框文件每次執行自己產生的。 */
export function readFrameMessage(data: unknown, nonce: string): FrameMessage | null {
  if (!data || typeof data !== 'object') return null;
  const message = data as Record<string, unknown>;
  if (message.channel !== CHECK_CHANNEL || message.nonce !== nonce) return null;
  const run = message.run;
  if (typeof run !== 'string' || !run || run.length > MAX_RUN_CHARS) return null;
  if (message.type === 'hello') return { type: 'hello', run };
  if (message.type !== 'report' || !Array.isArray(message.problems)) return null;
  const problems = message.problems
    .slice(0, MAX_FRAME_PROBLEMS)
    .filter((p): p is string => typeof p === 'string')
    .map((p) => clip(p, MAX_FRAME_PROBLEM_CHARS));
  return { type: 'report', run, problems };
}

/** 有問題就是出錯，沒有回報（null）就是沒能檢查。 */
export function statusFromProblems(problems: readonly string[] | null): ArtifactCheckStatus {
  if (problems === null) return 'unchecked';
  return problems.length > 0 ? 'error' : 'ok';
}

/**
 * 框從設好內容起 load 了幾次、文件執行了幾次（不同的 run）。每次執行一開始都會送「我在」，
 * 所以執行次數跟得上 load 次數，就是同一份內容（含成品自己重新載入）；跟不上就是換到了別的網址。
 */
export function keptUp(loads: number, runs: number): boolean {
  return runs >= loads;
}

/** 一個成品給後端的樣子：標題與問題截斷，問題最多 MAX_SENT_PROBLEMS 則。 */
function toSent(report: ArtifactRenderReport): ArtifactRenderReport {
  return {
    kind: report.kind,
    title: clip(report.title, MAX_TITLE_CHARS),
    status: report.status,
    problems: report.problems.slice(0, MAX_SENT_PROBLEMS).map((p) => clip(p, MAX_PROBLEM_CHARS)),
  };
}

/** 一則回覆的結果：最多 MAX_SENT_ITEMS 筆，其餘算進 more；沒有結果回 undefined。 */
export function buildSentReports(reports: ArtifactRenderReport[]): ArtifactRenderReports | undefined {
  if (reports.length === 0) return undefined;
  return {
    items: reports.slice(0, MAX_SENT_ITEMS).map(toSent),
    more: Math.max(0, reports.length - MAX_SENT_ITEMS),
  };
}
