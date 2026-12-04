/**
 * 專案 git 畫面的顯示規則（ADR-0341 PR 2）。
 *
 * repo 是代理人寫得到的：檔名與 commit 訊息可能有換行、ESC、改變文字方向（U+202E）、零寬字元，
 * 原樣顯示會騙人或弄亂畫面。顯示前把控制、格式、私用、未指定、行與段落分隔、孤立代理字元，
 * 以及一般空白以外的空白都寫成跳脫碼；反斜線寫成兩個（跳脫碼才不會被偽造）。
 */

const ESCAPED = /[\p{Cc}\p{Cf}\p{Co}\p{Cn}\p{Zl}\p{Zp}\p{Zs}\p{Cs}]/u;

function hex(value: number, width: number): string {
  return value.toString(16).padStart(width, "0");
}

/** 檔名、分支、commit 訊息、diff 的一行：不可印的字寫成 `\uXXXX`（BMP 外是 `\UXXXXXXXX`）。 */
export function shownGitText(text: string): string {
  let out = "";
  for (const ch of text) {
    const code = ch.codePointAt(0) ?? 0;
    if (ch === "\\") out += "\\\\";
    else if (ch !== " " && ESCAPED.test(ch)) out += code <= 0xffff ? `\\u${hex(code, 4)}` : `\\U${hex(code, 8)}`;
    else out += ch;
  }
  return out;
}

/** 側欄與頂列讀不了時的說明（翻譯 key）：先看細的原因，再看狀態。 */
export function gitStateKey(state: string, reason?: string | null): string {
  if (reason === "git_zone") return "git.state.git_zone";
  if (reason === "ignore_rules") return "git.state.ignore_rules";
  const known = ["no_git", "unsupported", "outside", "too_large", "timeout"];
  return known.includes(state) ? `git.state.${state}` : "git.state.unreadable";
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
