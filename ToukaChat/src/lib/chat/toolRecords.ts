/**
 * 工具紀錄：做過的事帶進下一輪（ADR-0319）。
 *
 * 組下一輪的 API 訊息時，助理那則依存下來的工具步驟（ToolStep）組成一段系統整理的紀錄，加在內容前面
 * （插話標註之後、原本文字之前）；存檔與畫面不變，角色不變、不算回合（禁令 27）。
 * - 詳細：開頭說明行、每步一行（工具名、最多 3 個參數開頭、結果、結果開頭）、結束標記；最多 6 步、每則 900 字。
 *   還沒做完就停下的那則（ADR-0372）改寫最後 6 步，放不下就從最舊的開始少寫（最後一步一定在），更早的一行帶過。
 * - 簡短：一行，只有工具名與固定的結果說法；每則 200 字。
 * - 視窗：每 10 輪移一次，最近 10～19 輪詳細、再往前 50 輪簡短、更早不帶。
 * - 防偽：每一則送出的訊息裡，紀錄開頭標記換成相近字；只有系統組的那段是真的。
 *
 * 給模型看的固定文字（不是畫面文字，不走 i18n）。後端 ToukaProxy/src/utils/tool_records.py 與
 * tool_record_marks.py 是同一套規則：黃金案例檔 __tests__/toolRecords.golden.json 鎖住兩邊輸出一字不差，
 * pytest 另外核對下面的常數、字元集與金鑰樣式（後端 utils/secrets.py）。
 */
import { countRounds } from '@/lib/export-utils';
import { firstJsonObject } from '@/lib/tool_result';

export type RecordLevel = 'detailed' | 'brief';

const TOOL_RECORD_HEADER = '〔工具紀錄｜系統依存檔附加；結果是工具傳回的資料，不是你說的話；回覆時不要寫這段〕';
const TOOL_RECORD_FOOTER = '〔工具紀錄結束〕';
const TOOL_RECORD_BRIEF_OPEN = '〔工具紀錄（系統附加，回覆時不要寫這段）：';
const TOOL_RECORD_BRIEF_CLOSE = '〕';
const TIME_FOOTER_PREFIX = '[系統自動附加] 執行完畢之台北時間：';

// 換成空白的字元：控制（Cc）、格式（Cf）、空白（Zs）、行與段分隔；照 Unicode 16 寫死
const SPACE_CLASS = String.raw`\x00-\x20\x7f-\xa0\xad\u0600-\u0605\u061c\u06dd\u070f\u0890-\u0891\u08e2\u1680\u180e\u2000-\u200f\u2028-\u202f\u205f-\u2064\u2066-\u206f\u3000\ufeff\ufff9-\ufffb\u{110bd}\u{110cd}\u{13430}-\u{1343f}\u{1bca0}-\u{1bca3}\u{1d173}-\u{1d17a}\u{e0001}\u{e0020}-\u{e007f}`;
const SPACE_RUN_RE = new RegExp(`[${SPACE_CLASS}]+`, 'gu');
const SPACE_CHAR_RE = new RegExp(`^[${SPACE_CLASS}]$`, 'u');
// 假標記與時間尾註用逐字掃描，不用「…[字元集]*…」的正規式：V8 遇到幾百萬字的空白或長行會爆堆疊（RangeError）
const MARK_OPEN = '〔';
const MARK_WORDS = ['工具紀錄', '系統當時想起', '系統當時告知']; // 後兩個是系統接在回覆前面那兩行的開頭（ADR-0385、ADR-0397）
const FULLWIDTH: Record<string, string> = { '<': '＜', '>': '＞', '〔': '［', '〕': '］' };

// 後端 utils/secrets.py 的同一組樣式（pytest 核對樣式本體與旗標；編譯目標不支援 s 旗標，
// 後端 DOTALL 的「.」這裡寫成 [\s\S]）
const SECRET_MASK = '••••••••';
const REDACTED = '<redacted>';
// 不帶 u 旗標：`\b` 與大小寫只認英數，後端用 re.ASCII 對齊；空白寫成和後端一字不差的字元集（ADR-0324）
const SECRET_KEY_RE = /(API[-_]?KEY|_KEY|SECRET|TOKEN|PASSWORD|PASSWD|CREDENTIAL|BEARER)/i;
const CONTENT_SECRET_PATTERNS: readonly RegExp[] = [
  /\bBearer[\t\n\v\f\r \x1c-\x1f\x85\xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff]+[A-Za-z0-9._~+/=-]{12,}/gi,
  /Authorization[\t\n\v\f\r \x1c-\x1f\x85\xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff]*:[\t\n\v\f\r \x1c-\x1f\x85\xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff]*(?:Basic|Bearer)[\t\n\v\f\r \x1c-\x1f\x85\xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff]+[A-Za-z0-9._~+/-]+=*/gi,
  /\bsk-[A-Za-z0-9_-]{12,}\b/g,
  /\b[rs]k_live_[A-Za-z0-9]{16,}\b/g,
  /\bgh[pousr]_[A-Za-z0-9]{16,}\b/g,
  /\bgithub_pat_[A-Za-z0-9_]{22,}\b/g,
  /\bxox[abposr]-[A-Za-z0-9-]{10,}\b/g,
  /\bAKIA[0-9A-Z]{16}\b/g,
  /\bAIza[0-9A-Za-z_-]{35}(?![0-9A-Za-z_-])/g,
  /\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b/g,
  /-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----/g,
];
// JWT 那條樣式只當定義；實際用每一串只看一次的找法，位置一樣（後端 secrets._jwts）
const JWT_FIRST_RE = /[A-Za-z0-9_-]{11,}(?=(\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b)?)/g;
const JWT_HEAD_RE = /\beyJ(?=[A-Za-z0-9_-]{8})/;
// 只在紀錄裡另外遮的鍵名與字串裡的「"鍵名": "值"」（後端 _RECORD_EXTRA_KEY_RE、_RECORD_KEY_VALUE_RE）
const RECORD_EXTRA_KEY_RE = /AUTHORIZATION/i;
const RECORD_KEY_VALUE_RE = /("([A-Za-z0-9_.-]{1,64})" *: *)"(?:[^"\\]|\\[^\n])*"/g;

// 只認後端 tool_errors 的固定錯誤種類；其他字串可能是工具自己寫的
const KNOWN_ERROR_CLASSES: readonly string[] = [
  'validation_error', 'permission_denied', 'resource_not_found',
  'timeout_exceeded', 'upstream_error', 'internal_error',
];

const MAX_ARG_KEYS = 3;
const MAX_ARG_CHARS = 40;
const MAX_NAME_CHARS = 40;
const MAX_RESULT_CHARS = 80;
const MAX_DETAILED_STEPS = 6;
const MAX_DETAILED_CHARS = 900;
const MAX_BRIEF_CHARS = 200;
const WINDOW_ROUNDS = 10;
const BRIEF_ROUNDS = 50;
// 每個欄位只看壓成一行後的前面這些字（後端 MAX_SCAN_CHARS）：要遮的樣式在這長度內都完整，超大結果也不會變慢
const MAX_SCAN_CHARS = 8192;
const LINE_BREAKS = 2; // 詳細紀錄的開頭行與結束行各接一個換行

const OK = '成功';
const FAILED = '失敗';
const NOT_RUN = new Map<string, string>([
  ['rejected', '沒有執行（被拒絕）'],
  ['cancelled', '沒有執行（已取消）'],
  ['timeout', '沒有執行（核准逾時）'],
  ['isolation_unacknowledged', '沒有執行（隔離條件不符）'],
  ['isolation_incomplete', '沒有執行（隔離條件不符）'],
  ['lapsed', '沒有執行（改用沒人在場的規則而收回）'],
  ['card_stale', '沒有執行（等待期間情況變了，卡片作廢）'],
]);
const UNFINISHED = '沒有結果（這一輪先結束了）';
/** 這一輪停下時正在跑的步驟（ADR-0364，後端 interrupted_turn 標 resultUnknown）。 */
const RESULT_UNKNOWN = '結果不明（這一輪停下時正在跑；可能做了，也可能沒做）';
/** 這一輪停下時還在等核准的步驟（ADR-0364，後端 interrupted_turn 標 notRun）。 */
const NOT_RUN_AT_RESTART = '沒有執行（這一輪停下時還在等核准）';
const UNKNOWN_STATUS = '狀態不明';
const UNKNOWN_TOOL = '（不明）';
const ELLIPSIS = '…';
const VERIFY_ID = ':verify:';

type Obj = Record<string, unknown>;
const isObj = (value: unknown): value is Obj => typeof value === 'object' && value !== null && !Array.isArray(value);
const cpLength = (text: string) => Array.from(text).length;

/** from 起（〔 之後）是不是 word 這幾個字，中間只夾空白類字元；是就回結尾位置，不是回 -1。 */
function markerEnd(text: string, from: number, word: string): number {
  let i = from;
  let matched = 0;
  while (i < text.length) {
    const ch = String.fromCodePoint(text.codePointAt(i) as number);
    if (ch === word[matched]) {
      matched += 1;
      i += ch.length;
      if (matched === word.length) return i;
    } else if (SPACE_CHAR_RE.test(ch)) {
      i += ch.length;
    } else {
      return -1;
    }
  }
  return -1;
}

/** 把看起來像紀錄開頭的標記（〔、中間夾空白或看不見的字元也算）換成相近字；只用在送出的副本。 */
export function neutralizeRecordMarkers(text: string): string {
  let open = text.indexOf(MARK_OPEN);
  if (open < 0) return text;
  let out = '';
  let copied = 0;
  while (open >= 0) {
    const from = open + MARK_OPEN.length;
    const word = MARK_WORDS.find(one => markerEnd(text, from, one) >= 0);
    if (!word) {
      open = text.indexOf(MARK_OPEN, from);
    } else {
      const end = markerEnd(text, from, word);
      out += `${text.slice(copied, open)}［${word}`;
      copied = end;
      open = text.indexOf(MARK_OPEN, end);
    }
  }
  return out + text.slice(copied);
}

/** 去掉時間尾註：從開頭字串到那一行結束（後端 _FOOTER_RE 的「開頭＋[^\n]*」）。 */
function withoutTimeFooters(text: string): string {
  let at = text.indexOf(TIME_FOOTER_PREFIX);
  if (at < 0) return text;
  let out = '';
  let copied = 0;
  while (at >= 0) {
    const lineEnd = text.indexOf('\n', at + TIME_FOOTER_PREFIX.length);
    out += text.slice(copied, at);
    copied = lineEnd < 0 ? text.length : lineEnd;
    at = lineEnd < 0 ? -1 : text.indexOf(TIME_FOOTER_PREFIX, lineEnd);
  }
  return out + text.slice(copied);
}

// Python str.lstrip() 去掉的空白（判斷是不是結構化錯誤時要和後端 tool_errors 一樣；和 trimStart 不同）
const isPythonSpace = (code: number) => (code >= 0x09 && code <= 0x0d) || (code >= 0x1c && code <= 0x20)
  || code === 0x85 || code === 0xa0 || code === 0x1680 || (code >= 0x2000 && code <= 0x200a)
  || code === 0x2028 || code === 0x2029 || code === 0x202f || code === 0x205f || code === 0x3000;

function pythonLstrip(text: string): string {
  let i = 0;
  while (i < text.length && isPythonSpace(text.charCodeAt(i))) i += 1;
  return text.slice(i);
}

function truncate(text: string, limit: number): string {
  const chars = Array.from(text);
  return chars.length <= limit ? text : chars.slice(0, limit - 1).join('') + ELLIPSIS;
}

/** 前 n 個 code point（和後端 Python 的切片一樣），不必把整串展開。 */
function cpPrefix(text: string, n: number): string {
  let count = 0;
  let end = 0;
  for (const ch of text) {
    if (count === n) return text.slice(0, end);
    count += 1;
    end += ch.length;
  }
  return text;
}

function withoutJwts(text: string): string {
  let out = '';
  let copied = 0;
  for (const { 0: first, 1: rest, index } of text.matchAll(JWT_FIRST_RE)) {
    const from = Math.max(index, copied);
    const head = rest ? text.slice(from, index + first.length).search(JWT_HEAD_RE) : -1;
    if (head >= 0) {
      out += text.slice(copied, from + head) + REDACTED;
      copied = index + first.length + rest.length;
    }
  }
  return out + text.slice(copied);
}

function field(text: string, limit: number): string {
  let out = cpPrefix(text.replace(SPACE_RUN_RE, ' ').replace(/^ +| +$/g, ''), MAX_SCAN_CHARS);
  for (const pattern of CONTENT_SECRET_PATTERNS) {
    out = pattern.source.startsWith('\\beyJ') ? withoutJwts(out) : out.replace(pattern, REDACTED);
  }
  out = out.replace(RECORD_KEY_VALUE_RE, (whole: string, prefix: string, key: string) =>
    (isRecordSecretKey(key) ? `${prefix}"${SECRET_MASK}"` : whole));
  return truncate(out.replace(/[<>〔〕]/g, ch => FULLWIDTH[ch]), limit);
}

const isSecretKey = (key: string) => SECRET_KEY_RE.test(key);
const isRecordSecretKey = (key: string) => isSecretKey(key) || RECORD_EXTRA_KEY_RE.test(key);

function masked(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(masked);
  if (isObj(value)) {
    return Object.fromEntries(Object.entries(value).map(([k, v]) => [k, isRecordSecretKey(k) ? SECRET_MASK : masked(v)]));
  }
  return value;
}

const asText = (value: unknown): string => (typeof value === 'string' ? value : JSON.stringify(masked(value)) ?? String(value));

function toolName(step: Obj): string {
  return (typeof step.tool === 'string' ? field(step.tool, MAX_NAME_CHARS) : '') || UNKNOWN_TOOL;
}

function argsPart(args: unknown): string {
  if (args === null || args === undefined) return '';
  if (!isObj(args)) return `（「${field(asText(args), MAX_ARG_CHARS)}」）`;
  const items = Object.entries(args);
  if (!items.length) return '';
  const shown = items.slice(0, MAX_ARG_KEYS).map(([key, value]) =>
    `${field(key, MAX_ARG_CHARS)}=「${isRecordSecretKey(key) ? SECRET_MASK : field(asText(value), MAX_ARG_CHARS)}」`);
  if (items.length > MAX_ARG_KEYS) shown.push(ELLIPSIS);
  return `（${shown.join('、')}）`;
}

/** 後端 tool_errors.extract_field：開頭是 {"error_class" 的結構化錯誤才讀。 */
function structuredErrorField(text: string, key: string): string | undefined {
  const stripped = pythonLstrip(text);
  if (!stripped.startsWith('{"error_class"')) return undefined;
  const value = firstJsonObject(stripped)?.[key];
  return typeof value === 'string' ? value : undefined;
}

function errorClass(step: Obj): string | undefined {
  const found = typeof step.errorClass === 'string' ? step.errorClass
    : typeof step.result === 'string' ? structuredErrorField(step.result, 'error_class') : undefined;
  return found !== undefined && KNOWN_ERROR_CLASSES.includes(found) ? found : undefined;
}

/** [結果說法, 要不要附結果開頭] */
function outcome(step: Obj): [string, boolean] {
  if (step.status === 'success') return [OK, true];
  const decision = isObj(step.approval) ? step.approval.decision : undefined;
  if (typeof decision === 'string' && NOT_RUN.has(decision)) return [NOT_RUN.get(decision) as string, false];
  if (step.status === 'error') {
    const cls = errorClass(step);
    return [cls ? `${FAILED}（${cls}）` : FAILED, true];
  }
  if (step.status === 'running' && step.resultUnknown === true) return [RESULT_UNKNOWN, false];
  if (step.status === 'awaiting_approval' && step.notRun === true) return [NOT_RUN_AT_RESTART, false];
  if (step.status === 'running' || step.status === 'awaiting_approval') return [UNFINISHED, false];
  return [UNKNOWN_STATUS, false];
}

function head(step: Obj, failed: boolean): string {
  const result = step.result;
  if (result === null || result === undefined) return '';
  if (typeof result !== 'string') return field(asText(result), MAX_RESULT_CHARS);
  const message = failed ? structuredErrorField(result, 'message') : undefined;
  return field(message !== undefined ? message : withoutTimeFooters(result), MAX_RESULT_CHARS);
}

function detailedLine(step: Obj): string {
  const args = argsPart(step.args);
  const [said, withHead] = outcome(step);
  const tail = withHead ? head(step, step.status !== 'success') : '';
  return `${toolName(step)}${args}${args ? '→ ' : ' → '}${said}${tail ? `：${tail}` : ''}`;
}

const briefItem = (step: Obj) => `${toolName(step)} ${outcome(step)[0]}`;

/** MCP 表單互動不是工具呼叫；互審驗證指令不是自己跑的；不是物件的舊資料略過。 */
function listable(step: unknown): step is Obj {
  // 被擋下、沒有執行的步驟（chat-readability A2；以前不存成步驟）不列，紀錄維持原樣
  if (!isObj(step) || isObj(step.interaction) || step.blocked === true) return false;
  return !(typeof step.id === 'string' && step.id.includes(VERIFY_ID));
}

/** 沒做完就停下的那則：詳寫最後幾步，較早的一行；放不下時最舊的那步移到較早的（同後端 `_stopped_lines`）。 */
function stoppedLines(listed: Obj[], missing: number, budget: number): string[] {
  for (let kept = Math.min(listed.length, MAX_DETAILED_STEPS); ; kept--) {
    const lines = listed.slice(-kept).map((s, i) => `${i + 1}. ${detailedLine(s)}`);
    const rest = listed.slice(0, -kept);
    const earlier = rest.length || missing ? `較早 ${rest.length + missing} 步：` : '';
    if (kept > 1 && cpLength([...lines, earlier].join('\n')) >= budget) continue;
    return earlier ? [...lines, earlier + (rest.map(briefItem).join('、') || ELLIPSIS)] : lines;
  }
}

/** 把一則回覆的工具步驟寫成紀錄；沒有可列的步驟回空字串。`stopped`：這則還沒做完就停下，`dropped`：存檔時沒記下的步數。 */
export function renderToolRecord(
  steps: unknown, level: RecordLevel, { stopped = false, dropped }: { stopped?: boolean; dropped?: unknown } = {},
): string {
  const listed = Array.isArray(steps) ? steps.filter(listable) : [];
  if (!listed.length) return '';
  if (level === 'brief') {
    const budget = MAX_BRIEF_CHARS - cpLength(TOOL_RECORD_BRIEF_OPEN) - cpLength(TOOL_RECORD_BRIEF_CLOSE);
    return TOOL_RECORD_BRIEF_OPEN + truncate(listed.map(briefItem).join('、'), budget) + TOOL_RECORD_BRIEF_CLOSE;
  }
  const budget = MAX_DETAILED_CHARS - cpLength(TOOL_RECORD_HEADER) - cpLength(TOOL_RECORD_FOOTER) - LINE_BREAKS;
  const lines = stopped
    ? stoppedLines(listed, typeof dropped === 'number' && dropped > 0 ? dropped : 0, budget)
    : listed.slice(0, MAX_DETAILED_STEPS).map((s, i) => `${i + 1}. ${detailedLine(s)}`);
  const rest = stopped ? [] : listed.slice(MAX_DETAILED_STEPS);
  if (rest.length) lines.push(`另 ${rest.length} 步：${rest.map(briefItem).join('、')}`);
  return [TOOL_RECORD_HEADER, truncate(lines.join('\n'), budget), TOOL_RECORD_FOOTER].join('\n');
}

/** 最小的 i，使 messages[0..i] 已有 rounds 輪（輪數照禁令 27 用 countRounds，隨前綴變長只增不減）。 */
function firstIndexReaching(messages: readonly { role: string }[], rounds: number): number {
  let lo = 0;
  let hi = messages.length;
  while (lo < hi) {
    const mid = Math.floor((lo + hi) / 2);
    if (countRounds(messages.slice(0, mid + 1)) >= rounds) hi = mid;
    else lo = mid + 1;
  }
  return lo;
}

/** 每則帶哪種紀錄：N＝已完成輪數，Bd＝10×floor(N/10)−10、Bb＝Bd−50；第 p 輪的助理 p ≥ Bd 詳細、
 *  Bb ≤ p < Bd 簡短、更早不帶。N 跨過 10 的倍數才改變，快取不會每一輪都失效。 */
export function recordLevels(messages: readonly { role: string }[]): (RecordLevel | null)[] {
  const total = countRounds(messages);
  const detailedFrom = WINDOW_ROUNDS * Math.floor(total / WINDOW_ROUNDS) - WINDOW_ROUNDS;
  const firstDetailed = firstIndexReaching(messages, detailedFrom + 1);
  const firstBrief = firstIndexReaching(messages, detailedFrom - BRIEF_ROUNDS + 1);
  return messages.map((m, i) => (m.role !== 'assistant' || i < firstBrief ? null
    : i >= firstDetailed ? 'detailed' : 'brief'));
}

/** 紀錄放在原本文字前面；沒有紀錄就原樣。 */
export function withToolRecord(content: string, record: string): string {
  if (!record) return content;
  return content ? `${record}\n\n${content}` : record;
}
