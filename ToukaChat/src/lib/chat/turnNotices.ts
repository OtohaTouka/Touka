/**
 * ADR-0322 PR 2b：畫面上的小提示。工具計時、攔截、工具輪額度、中斷、拒答與各種警告這類系統說明，
 * 由後端以 turn_notice 事件送來（以前混在回覆文字裡）；存在助理節點的 notices（只存種類與參數），
 * 照種類用 i18n 顯示，不送給模型（只有 recalled 帶的那一行會，見 recalledNote.ts；environment_changed 的由後端組）。
 *
 * 常數與後端 ToukaProxy/src/utils/turn_notices.py 同名常數一字不差（pytest 讀這個檔比對，
 * 只在這裡用的常數不匯出）；
 * 舊回覆裡的日誌行組歷史時拿掉，黃金案例前後端共用（__tests__/legacyLogLines.golden.json）。
 */

export const TURN_NOTICE_EVENT = 'turn_notice';
export const MAX_NOTICES_PER_NODE = 50;
export const MAX_NOTICE_CHARS = 300;
const LEGACY_LOG_MAX_MIDDLE = 300;

const TURN_NOTICE_KINDS = [
  'tool_finished',
  'tool_failed',
  'tool_exception',
  'tool_blocked',
  'hook_denied',
  'approval_blocked',
  'review_denied',
  'rounds_exhausted',
  'cost_exhausted',
  'interrupted',
  'refusal',
  'safety_filtered',
  'tool_hallucination',
  'record_imitation',
  'memory_hallucination',
  'honesty_warning',
  'review_grant_created',
  'review_grant_revoked',
  'presence_lapsed',
  'presence_restored',
  'presence_rounds_exhausted',
  'context_trimmed',
  'context_compacted',
  'context_compaction_stuck',
  'output_truncated',
  'auto_continued',
  'reviewer_stopped',
  'record_not_kept',
  'recalled',
  'person_first',
  'environment_changed',
  'own_notes'
] as const;

/** 審查員改了授權清單（ADR-0357）：不是警告，另外顯示，也能展開。 */
const GRANT_NOTICE_KINDS: readonly string[] = ['review_grant_created', 'review_grant_revoked'];

/** 一輪內整理（ADR-0369）、寫到輸出上限自動接著寫（ADR-0373）、心跳讓你先（ADR-0393）：畫成分隔線，不算警告。 */
const DIVIDER_NOTICE_KINDS: readonly string[] = ['context_compacted', 'auto_continued', 'person_first'];

export type TurnNoticeKind = (typeof TURN_NOTICE_KINDS)[number];

/**
 * chat-readability A2：只講單一工具的小提示（帶 call_id）。畫面上那個工具已經有一列時不重複列出；
 * 其他種類是整回合的警告，醒目顯示。
 */
const PER_TOOL_NOTICE_KINDS = [
  'tool_finished',
  'tool_failed',
  'tool_exception',
  'tool_blocked',
  'hook_denied',
  'approval_blocked',
  'review_denied'
] as const;

export interface TurnNotice {
  kind: TurnNoticeKind;
  params: Record<string, string | number>;
}

/** 後一則帶到目前為止的總數，蓋掉同種類的前一則（位置不變，滿了也照樣更新）：一輪只留一則（ADR-0368）。 */
const REPLACED_NOTICE_KINDS = [
  'context_trimmed',
  'auto_continued'
] as const;

/**
 * 有上限；滿了時，不是單一工具的種類還進得去，擠掉最舊的單一工具小提示、先擠計時；沒有的話擠最舊的灰字，
 * 「收起一直有效的」除外（同後端 `add_notice`）。
 * REPLACED_NOTICE_KINDS 的種類蓋掉同種類的前一則，不另加一則。
 */
export function addNotice(notices: TurnNotice[], notice: TurnNotice): TurnNotice[] {
  const earlier = (REPLACED_NOTICE_KINDS as readonly string[]).includes(notice.kind)
    ? notices.findIndex((kept) => kept.kind === notice.kind)
    : -1;
  if (earlier >= 0) return notices.map((kept, index) => (index === earlier ? notice : kept));
  if (notices.length < MAX_NOTICES_PER_NODE) return [...notices, notice];
  const perTool = (kind: string) => (PER_TOOL_NOTICE_KINDS as readonly string[]).includes(kind);
  const timing = notices.findIndex((kept) => kept.kind === 'tool_finished');
  const tool = timing >= 0 ? timing : notices.findIndex((kept) => perTool(kept.kind));
  const spare = tool >= 0 ? tool : notices.findIndex(({ kind, params }) => kind === 'own_notes' && params.done !== 'away_always');
  if (perTool(notice.kind) || spare < 0) return notices;
  return [...notices.slice(0, spare), ...notices.slice(spare + 1), notice];
}

/**
 * 舊對話裡的日誌行：[開頭, 結尾]。從開頭比對到它產生時自帶的結尾為止，不要求在行首；
 * 中間不能換行、不能有結尾的第一個字、不能超過 LEGACY_LOG_MAX_MIDDLE；結尾空字串表示開頭就是整段。
 * 結尾是換行的，在全文最後少了那個換行也算；固定的整行寫兩筆（帶換行與不帶換行）。
 * 記的是舊對話裡實際有的格式，不跟著目前的提示文字改。
 */
const LEGACY_LOG_LINES: ReadonlyArray<readonly [string, string]> = [
  ['🚫 攔截未授權調用: ', '\n'],
  ['🚫 hook 拒絕: ', '\n'],
  ['🖐️ 待審批攔截（fail-closed）: ', '\n'],
  ['✅ `時間記錄：', '`\n'],
  ['❌ `工具執行失敗`\n', ''],
  ['❌ `工具執行失敗`', ''],
  ['❌ 執行發生例外：', '\n'],
  ['⏹️ 已由使用者中斷。', ''],
  ['⚠️ 已達總量上限（累計成本），進行最後總結。\n', ''],
  ['⚠️ 已達總量上限（累計成本），進行最後總結。', ''],
  ['⚠️ 工具輪額度已盡（', '），進行最後總結。\n'],
  ['⚠️ 模型拒絕回答。', ''],
  ['⚠️ 模型拒絕回答：', ''],
  ['⚠️ 回應被廠商的安全過濾擋下。', ''],
  ['⚠️ **[工具幻覺警告]** ', '。'],
  ['⚠️ **[記憶幻覺警告]** ', '。'],
  ['⚠️ **[誠實度警報]** ', '不要憑空編造。']
];

/** 截到 MAX_NOTICE_CHARS 個字（和後端一樣以 code point 算）。 */
function capped(text: string): string {
  const chars = Array.from(text);
  return chars.length <= MAX_NOTICE_CHARS ? text : chars.slice(0, MAX_NOTICE_CHARS).join('');
}

function cleanParams(params: Record<string, unknown>): Record<string, string | number> {
  const out: Record<string, string | number> = {};
  for (const [key, value] of Object.entries(params)) {
    if (typeof value === 'string') out[capped(key)] = capped(value);
    else if (typeof value === 'number' && Number.isInteger(value)) out[capped(key)] = value;
  }
  return out;
}

function isKind(value: unknown): value is TurnNoticeKind {
  return typeof value === 'string' && (TURN_NOTICE_KINDS as readonly string[]).includes(value);
}

/**
 * 分成八份，各自照原本的順序：
 * - byStep：單一工具的灰字，同一個工具編號已經有工具列的，交給那一列顯示（不在下面重複列）；
 * - toolNotes：其餘單一工具的灰字（對不上的、舊資料沒有編號的）；
 * - grants：審查員記下或取消的授權；
 * - dividers：較早的內容已整理（分隔線）；
 * - recalled：這一輪想起了以前的話（ADR-0385），灰字；
 * - environment：這一輪告訴了靈魂哪些設定改過（ADR-0397），灰字；
 * - ownNotes：靈魂記下、改了、收起自己的筆記（ADR-0403），合成一行灰字；
 * - warnings：整回合的警告。
 */
export function splitNotices(
  notices: readonly TurnNotice[],
  stepIds: ReadonlySet<string>,
): {
  toolNotes: TurnNotice[]; grants: TurnNotice[]; dividers: TurnNotice[]; recalled: TurnNotice[]; environment: TurnNotice[];
  ownNotes: TurnNotice[]; warnings: TurnNotice[]; byStep: Map<string, TurnNotice[]>;
} {
  const toolNotes: TurnNotice[] = [];
  const grants: TurnNotice[] = [];
  const dividers: TurnNotice[] = [];
  const recalled: TurnNotice[] = [];
  const environment: TurnNotice[] = [];
  const ownNotes: TurnNotice[] = [];
  const warnings: TurnNotice[] = [];
  const byStep = new Map<string, TurnNotice[]>();
  for (const notice of notices) {
    if (GRANT_NOTICE_KINDS.includes(notice.kind)) {
      grants.push(notice);
      continue;
    }
    if (DIVIDER_NOTICE_KINDS.includes(notice.kind)) {
      dividers.push(notice);
      continue;
    }
    if (notice.kind === 'recalled') {
      recalled.push(notice);
      continue;
    }
    if (notice.kind === 'environment_changed') {
      environment.push(notice);
      continue;
    }
    if (notice.kind === 'own_notes') {
      ownNotes.push(notice);
      continue;
    }
    if (!(PER_TOOL_NOTICE_KINDS as readonly string[]).includes(notice.kind)) {
      warnings.push(notice);
      continue;
    }
    const callId = notice.params.call_id;
    if (typeof callId === 'string' && stepIds.has(callId)) {
      byStep.set(callId, [...(byStep.get(callId) ?? []), notice]);
      continue;
    }
    toolNotes.push(notice);
  }
  return { toolNotes, grants, dividers, recalled, environment, ownNotes, warnings, byStep };
}

/** 串流事件 → 存進節點的小提示；種類不認得或參數不是物件就不存。 */
export function parseTurnNoticeEvent(event: Record<string, unknown>): TurnNotice | null {
  const { params } = event;
  if (event.type !== TURN_NOTICE_EVENT || !isKind(event.kind) ||
      typeof params !== 'object' || params === null || Array.isArray(params)) return null;
  return { kind: event.kind, params: cleanParams(params as Record<string, unknown>) };
}

function stripOne(text: string, start: string, end: string): string {
  let out = '';
  let pos = 0;
  for (;;) {
    const found = text.indexOf(start, pos);
    if (found < 0) return out + text.slice(pos);
    const after = found + start.length;
    let stop = after;
    if (end) {
      let closing = text.indexOf(end, after);
      let length = end.length;
      const bare = end.replace(/\n+$/, '');
      if (closing < 0 && bare !== end && text.endsWith(bare) && text.length - bare.length >= after) {
        closing = text.length - bare.length;
        length = bare.length;
      }
      const middle = closing >= 0 ? text.slice(after, closing) : '';
      if (closing < 0 || Array.from(middle).length > LEGACY_LOG_MAX_MIDDLE ||
          middle.includes('\n') || middle.includes(end[0])) {
        out += text.slice(pos, after);
        pos = after;
        continue;
      }
      stop = closing + length;
    }
    out += text.slice(pos, found);
    pos = stop;
  }
}

/** 拿掉舊日誌行；有拿掉才去掉前後多出來的換行，沒有就原樣返回。 */
export function stripLegacyLogLines(text: string): string {
  let stripped = text;
  for (const [start, end] of LEGACY_LOG_LINES) stripped = stripOne(stripped, start, end);
  return stripped === text ? text : stripped.replace(/^\n+|\n+$/g, '');
}
