/**
 * 成品框送回的點擊（ADR-0348 修訂 B2）：純函式與常數。
 *
 * 框只能說「點了哪個部位」，部位只有固定名單；送進對話的句子由頁面寫死、走翻譯，框寫不了字。
 * 一下點擊要像真人操作才收（`looksHuman`），停手後合成一句；時間一律用 `getSystemEpoch()`。
 * 2026-12-08 修訂：部位細分成 17 個（不分左右；hair 含額頭，就是摸頭），舊名照樣收、換成新名。
 */
import type { Session } from '@/lib/types';
import { canonicalSoulId } from '@/lib/session_tree';
import { GROUP_CHAT_ID } from '@/lib/chat/messageNavigation';

export const CHAT_TOUCH_CHANNEL = 'touka-chat-touch';
const TOUCH_PARTS = [
  'hair', 'cheek', 'eye', 'nose', 'mouth', 'neck', 'shoulder', 'upper_arm', 'forearm', 'hand',
  'upper_chest', 'chest', 'belly', 'crotch', 'thigh', 'calf', 'foot',
] as const;
export type TouchPart = (typeof TOUCH_PARTS)[number];
/** 2026-12-08 以前的部位名照樣收、換成新名，已經寫好的成品不壞（Map 查不到原型上的名字）。 */
const LEGACY_PARTS: ReadonlyMap<string, TouchPart> = new Map([
  ['head', 'hair'], ['head_pat', 'hair'], ['face', 'cheek'], ['body', 'belly'],
]);
/** 停手多久才合成一句送出。 */
export const TOUCH_MERGE_MS = 1500;
/**
 * 真人操作的有效期（Chromium 是 5 秒）再留一點餘裕。三處共用：上層自己最近有操作、
 * 剛回完（待機還沒滿這麼久）、上一批最後一下之後的冷卻期，這段時間內的點擊都不收。
 */
export const ACTIVATION_WINDOW_MS = 5500;
/** 給人看的等待秒數：門檻無條件進位（提示與說明用，翻譯檔不寫字面秒數）。 */
export const TOUCH_WAIT_SECONDS = Math.ceil(ACTIVATION_WINDOW_MS / 1000);
/** 每分鐘最多送幾則（滑動時間窗、全域一份）。 */
export const MAX_TOUCH_PER_MINUTE = 3;
export const TOUCH_RATE_WINDOW_MS = 60_000;
/** 連續幾則點擊訊息之間都沒打字送出，就把開關關掉。 */
export const TOUCH_STREAK_LIMIT = 5;
/** 一句裡每個部位最多算幾下。 */
export const MAX_COUNT_PER_PART = 9;

/** 一批點擊：部位與次數，照第一次點的順序。 */
export type TouchBatch = ReadonlyArray<readonly [TouchPart, number]>;

const isPart = (value: string): value is TouchPart => (TOUCH_PARTS as readonly string[]).includes(value);

/** 只收這個頻道、這個 nonce、名單內的部位（舊名換成新名）；其他一律 null。 */
export function readTouchMessage(data: unknown, nonce: string): TouchPart | null {
  if (typeof data !== 'object' || data === null) return null;
  const message = data as Record<string, unknown>;
  if (message.channel !== CHAT_TOUCH_CHANNEL || message.nonce !== nonce || message.type !== 'touch') return null;
  const part = message.part;
  if (typeof part !== 'string') return null;
  return isPart(part) ? part : LEGACY_PARTS.get(part) ?? null;
}

export function addTouch(batch: TouchBatch, part: TouchPart): TouchBatch {
  const index = batch.findIndex(([name]) => name === part);
  if (index < 0) return [...batch, [part, 1]];
  return batch.map((entry, i) => (i === index ? [part, Math.min(entry[1] + 1, MAX_COUNT_PER_PART)] as const : entry));
}

type Translate = (key: string, options?: Record<string, unknown>) => string;

/** 合成送出的句子，例如「（摸了摸妳的頭 3 下，又握了握妳的手）」。 */
export function touchSentence(batch: TouchBatch, t: Translate): string {
  const actions = batch.map(([part, count]) => {
    const action = t(`chat.touch.part.${part}`);
    return count > 1 ? t('chat.touch.times', { action, count }) : action;
  });
  return t('chat.touch.sentence', { actions: actions.join(t('chat.touch.joiner')) });
}

export interface HumanSignals {
  /** 框裡剛有真人操作時，上層的 `navigator.userActivation.isActive` 也會是 true。 */
  activationActive: boolean;
  /** `document.activeElement` 是這個框。 */
  activeIsFrame: boolean;
  /** 焦點是真人點進這個框的（上層失去焦點那一刻有真人操作、上層自己最近沒操作），不是框自己 `focus()` 搶的。 */
  focusEnteredCleanly: boolean;
  hasFocus: boolean;
  visible: boolean;
  /** 上層頁面自己最後一次收到操作的時間。 */
  parentInputAt: number;
  now: number;
}

/**
 * 像不像真人點了這個框：有真人操作、焦點在框上而且是真人點進來的、分頁看得見，上層自己最近沒有操作。
 * 排除框趁使用者在上層打字或按開關時搶焦點，也排除框自己搶到焦點後、使用者以為在輸入框而按下的鍵。
 */
export function looksHuman(s: HumanSignals): boolean {
  return s.activationActive && s.activeIsFrame && s.focusEnteredCleanly && s.hasFocus && s.visible
    && s.now - s.parentInputAt >= ACTIVATION_WINDOW_MS;
}

/**
 * 只差「焦點是真人點進來的」這一項（被拒時在開關下方說明怎麼解開）。綁在 `looksHuman` 上，那邊加條件這裡跟著走。
 * 要有真人操作、上層安靜 5.5 秒（真人操作 5 秒就到期），框單靠自己湊不出來。
 */
export function stuckOnFocusEntry(s: HumanSignals): boolean {
  return !s.focusEnteredCleanly && looksHuman({ ...s, focusEnteredCleanly: true });
}

/** 滑動時間窗裡送過幾則。 */
export function recentCount(times: readonly number[], now: number): number {
  return times.filter((time) => now - time < TOUCH_RATE_WINDOW_MS).length;
}

const SAFE_LEVELS = new Set(['Manual', 'Auto']);
const normalized = (id: string) => canonicalSoulId(id).toLowerCase();

/**
 * 哪些對話開放點擊：靈魂的家對話（不含舊家、無痕、群聊），模型選的就是這個靈魂，
 * 畫面上與存下來的模式都是 Manual 或 Auto（沒存過算 Manual），沒開深入研究與 MCP 動態掛載。
 * 子對話照禁令 57 指家對話以外的對話，一樣不開放。
 */
export function touchAllowedFor({ session, selectedModel, authLevel, incognito }: {
  session: Pick<Session, 'is_home' | 'is_old_home' | 'agent_id' | 'auth_level' | 'deepResearch' | 'mcpDispatcher'> | undefined;
  selectedModel: string;
  authLevel: string;
  incognito: boolean;
}): boolean {
  if (!session || !session.is_home || session.is_old_home || incognito || session.deepResearch || session.mcpDispatcher) return false;
  const soul = session.agent_id;
  if (!soul || normalized(soul) === GROUP_CHAT_ID.toLowerCase()) return false;
  if (!selectedModel || normalized(selectedModel) !== normalized(soul)) return false;
  return SAFE_LEVELS.has(authLevel) && SAFE_LEVELS.has(session.auth_level ?? 'Manual');
}
