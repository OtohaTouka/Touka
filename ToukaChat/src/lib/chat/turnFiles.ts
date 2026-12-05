/**
 * ADR-0341 PR 3：回合卡片。後端在回合開始與結束各拍一次專案快照，送 turn_files 事件；
 * 存在助理節點的 changedFiles，只給畫面看，不送給模型（buildApiHistory 只送內容）。
 *
 * 常數與後端 ToukaProxy/src/utils/turn_files.py 同名常數一字不差（pytest 讀這個檔比對，
 * 只在這裡用的常數不匯出）；
 * 驗證規則和後端 stored_turn_files 一樣：形狀不對整個不收（存下的節點也照這裡讀）。
 */

export const TURN_FILES_EVENT = 'turn_files';
export const CHANGED_FILES_FIELD = 'changedFiles';
export const MAX_TURN_FILES = 200;
export const MAX_TURN_COMMITS = 50;
export const MAX_PATH_CHARS = 4096;
export const MAX_PROJECT_CHARS = 200;
// no_git／outside／unsupported／too_large 只在一頭是那樣時送（開始和結束都是的不送卡片）；failed 是意外出錯
const TURN_FILES_STATES = ['ok', 'busy', 'failed', 'too_large', 'timeout', 'unsupported', 'no_git', 'outside'] as const;
const FILE_CHANGES = ['added', 'modified', 'deleted', 'unreadable'] as const;

export type TurnFilesState = (typeof TURN_FILES_STATES)[number];
export type FileChange = (typeof FILE_CHANGES)[number];

export interface TurnFile {
  path: string;
  change: FileChange;
  additions: number | null;
  deletions: number | null;
  /** 回合結束時的內容編號；隱藏的、太大的、另一個 repo、不讀的沒有。 */
  hash: string | null;
}

export interface TurnFiles {
  /** 專案編號；太長時後端不帶（null），卡片不能點開 diff。 */
  project: string | null;
  state: TurnFilesState;
  /** 回合開始與結束時的 HEAD。 */
  base: string | null;
  head: string | null;
  /** 回合中新增的 commit 數；null 是算不出來（state 不是 ok 時也是），MAX_TURN_COMMITS 是「以上」。 */
  commits: number | null;
  config_changed: boolean;
  truncated: boolean;
  approximate: boolean;
  /** 名稱不安全、沒進去看的資料夾數。 */
  unlisted: number;
  files: TurnFile[];
}

const OID = /^[0-9a-f]{40}$/;

function isCount(value: unknown, limit?: number): value is number {
  return Number.isInteger(value) && (value as number) >= 0 && (limit === undefined || (value as number) <= limit);
}

function isOid(value: unknown): value is string | null {
  return value === null || (typeof value === 'string' && OID.test(value));
}

function isOneOf<T extends string>(list: readonly T[], value: unknown): value is T {
  return typeof value === 'string' && (list as readonly string[]).includes(value);
}

function parseFile(raw: unknown): TurnFile | null {
  if (typeof raw !== 'object' || raw === null || Array.isArray(raw)) return null;
  const { path, change, additions, deletions, hash } = raw as Record<string, unknown>;
  const lines = [additions, deletions].every((value) => value === null || isCount(value));
  if (typeof path !== 'string' || !path || Array.from(path).length > MAX_PATH_CHARS ||
      !isOneOf(FILE_CHANGES, change) || !isOid(hash) || !lines) return null;
  return { path, change, additions: additions as number | null, deletions: deletions as number | null, hash };
}

/** 事件或存下的 changedFiles；形狀不對（種類、編號、上限）回 null。 */
export function parseTurnFiles(raw: unknown): TurnFiles | null {
  if (typeof raw !== 'object' || raw === null || Array.isArray(raw)) return null;
  const event = raw as Record<string, unknown>;
  const { project, state, base, head, commits, unlisted, files } = event;
  const flags = ['config_changed', 'truncated', 'approximate'].every((key) => typeof event[key] === 'boolean');
  const projectOk = project === null ||
    (typeof project === 'string' && project.length > 0 && Array.from(project).length <= MAX_PROJECT_CHARS);
  if (!projectOk ||
      !isOneOf(TURN_FILES_STATES, state) || !isOid(base) || !isOid(head) ||
      !(commits === null || isCount(commits, MAX_TURN_COMMITS)) || !isCount(unlisted) || !flags ||
      !Array.isArray(files) || files.length > MAX_TURN_FILES) return null;
  const parsed = files.map(parseFile);
  if (parsed.some((file) => file === null)) return null;
  return {
    project: project as string | null, state, base, head, commits: commits as number | null, unlisted,
    config_changed: event.config_changed as boolean, truncated: event.truncated as boolean,
    approximate: event.approximate as boolean, files: parsed as TurnFile[],
  };
}
