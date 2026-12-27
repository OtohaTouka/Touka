import type { ToolStep } from '@/lib/tree_history';
import { showHiddenAndBlank } from '@/lib/visible_text';

const LOCAL_TERMINAL = 'local_terminal';
const REFUSED = 'chat.local_program.refused.';
/** 沒有做的原因代碼 → 畫面上的句子；意思一樣的共用一句。其他的看後端給的英文說明。 */
const REFUSED_WORDS: Readonly<Record<string, string>> = {
  presence_lapsed: 'away',
  no_lease: 'no_lease',
  run_no_lease: 'no_lease',
  run_other_lease: 'other_lease',
  run_paused: 'no_lease',
  old_helper: 'old_helper',
  no_folder: 'no_folder',
  shared_soul: 'shared_soul',
  folder_not_chosen: 'folder_not_chosen',
  folder_taken: 'folder_taken',
  folder_unclear: 'folder_unclear',
  network_unclear: 'network_unclear',
  folder_paused: 'folder_paused',
  folders_unknown: 'folders_unknown',
  run_rejected: 'rejected',
  run_no_answer: 'no_answer',
};

/** 小幫手的視窗正在等人按（ADR-0353 PR 7b）。Touka 重開後不知道結果的不算。 */
export function waitsAtHelper(step: ToolStep): boolean {
  return step.status === 'running' && step.waitingAtHelper === true && step.resultUnknown !== true;
}

/** 這個程式隔離在哪個開放的資料夾；不是要跑程式就是 null。名稱是模型寫的，看不見的字元標出來。 */
export function programFolder({ tool, args }: ToolStep): string | null {
  if (tool !== LOCAL_TERMINAL || !args || typeof args !== 'object') return null;
  const { action, folder } = args as Record<string, unknown>;
  return action === 'run' && typeof folder === 'string' && folder ? showHiddenAndBlank(folder, '') : null;
}

/** 沒有在使用者的電腦上做的原因：翻譯的鍵；別的工具、不認得的代碼是 null。 */
export function refusalKey(tool: string, reason: string | undefined): string | null {
  const words = tool === LOCAL_TERMINAL && reason && Object.hasOwn(REFUSED_WORDS, reason) ? REFUSED_WORDS[reason] : null;
  return words && `${REFUSED}${words}`;
}
