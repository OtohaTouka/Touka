/**
 * 專案 git 畫面的顯示規則（ADR-0341 PR 2）。
 *
 * repo 是代理人寫得到的：檔名與 commit 訊息可能有換行、ESC、改變文字方向（U+202E）、零寬字元，
 * 原樣顯示會騙人或弄亂畫面。顯示前把控制、格式、私用、未指定、行與段落分隔、孤立代理字元、
 * 預設可忽略的字元（異體字選擇符等）、點字空白，以及一般空白以外的空白都寫成跳脫碼；反斜線寫成兩個
 * （跳脫碼才不會被偽造）。後端 `git` 工具用同一套規則（`utils/hidden_text.escape_hidden`，`test_git_tool.py` 對照）。
 */

const ESCAPED = /[\p{Cc}\p{Cf}\p{Co}\p{Cn}\p{Zl}\p{Zp}\p{Zs}\p{Cs}\p{Default_Ignorable_Code_Point}]/u;
/** 點字空白：看起來是空白，類別卻是符號。 */
const BLANK_LOOKING = new Set([String.fromCodePoint(0x2800)]);
/**
 * 一般文字（commit 訊息、作者、diff 的行）照樣顯示的：tab、全形空白、表情符號的兩個選擇符。
 * 名稱（檔名、分支、worktree、專案名）連它們也跳脫（`main` 加 U+FE0F 在畫面上就是 `main`）。
 */
const TEXT_KEEPS: ReadonlySet<string> = new Set(["\t", ...[0x3000, 0xfe0e, 0xfe0f].map((code) => String.fromCodePoint(code))]);
const NO_KEEPS: ReadonlySet<string> = new Set();

function hex(value: number, width: number): string {
  return value.toString(16).padStart(width, "0");
}

function escaped(text: string, keeps: ReadonlySet<string>): string {
  let out = "";
  for (const ch of text) {
    const code = ch.codePointAt(0) ?? 0;
    if (ch === "\\") out += "\\\\";
    else if (ch !== " " && !keeps.has(ch) && (ESCAPED.test(ch) || BLANK_LOOKING.has(ch) || TEXT_KEEPS.has(ch))) {
      out += code <= 0xffff ? `\\u${hex(code, 4)}` : `\\U${hex(code, 8)}`;
    } else out += ch;
  }
  return out;
}

/** 檔名、分支、worktree、專案名：不可印的字寫成 `\uXXXX`（BMP 外是 `\UXXXXXXXX`）。 */
export function shownGitName(name: string): string {
  return escaped(name, NO_KEEPS);
}

/** commit 訊息、作者：同 `shownGitName`，但留下 tab、全形空白與表情符號的選擇符。 */
export function shownGitText(text: string): string {
  return escaped(text, TEXT_KEEPS);
}

/** diff 的一行：同 `shownGitText`，行尾一個 CR（CRLF 的檔）不顯示。 */
export function shownDiffLine(line: string): string {
  return shownGitText(line.endsWith("\r") ? line.slice(0, -1) : line);
}

/** 側欄與頂列讀不了時的說明（翻譯 key）：先看細的原因，再看狀態。 */
export function gitStateKey(state: string, reason?: string | null): string {
  if (reason === "git_zone") return "git.state.git_zone";
  if (reason === "ignore_rules") return "git.state.ignore_rules";
  const known = ["no_git", "unsupported", "outside", "too_large", "timeout"];
  return known.includes(state) ? `git.state.${state}` : "git.state.unreadable";
}

/** 讀不了（沒有 git 以外的狀態）時看不出不帶參數的 push 會推到哪裡：側欄與頂列都要說。 */
export function gitPushUnknown(state: string): boolean {
  return state !== "ok" && state !== "no_git";
}

/** 側欄檔案的分組：衝突、已暫存、已修改、新檔（同一個檔可以同時已暫存又已修改）。 */
export type GitFileGroup = "conflicts" | "staged" | "unstaged" | "untracked";

const CONFLICTS = new Set(["UU", "AA", "UD", "DU", "AU", "UA", "DD"]);

export function gitFileGroups(staged: string, worktree: string): GitFileGroup[] {
  if (CONFLICTS.has(staged + worktree)) return ["conflicts"];
  if (staged === "?") return ["untracked"];
  const groups: GitFileGroup[] = [];
  if (staged !== ".") groups.push("staged");
  if (worktree !== ".") groups.push("unstaged");
  return groups;
}
