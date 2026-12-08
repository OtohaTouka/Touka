/**
 * ADR-0348 修訂 B2：成品框送回的點擊。部位名單固定、句子由頁面寫死；真人判斷、合併、次數上限、開放的對話。
 */
import { describe, it, expect } from 'vitest';
import {
  ACTIVATION_WINDOW_MS, addTouch, CHAT_TOUCH_CHANNEL, looksHuman, MAX_COUNT_PER_PART, readTouchMessage,
  recentCount, stuckOnFocusEntry, TOUCH_RATE_WINDOW_MS, TOUCH_WAIT_SECONDS, touchAllowedFor, touchSentence, type TouchBatch,
} from '../chatTouch';

const t = (key: string, o?: Record<string, unknown>) =>
  key === 'chat.touch.times' ? `${o?.action}×${o?.count}`
    : key === 'chat.touch.joiner' ? '，又'
      : key === 'chat.touch.sentence' ? `（${o?.actions}）`
        : key.replace('chat.touch.part.', '<') + '>';

describe('readTouchMessage', () => {
  const msg = (extra: Record<string, unknown>) => ({ channel: CHAT_TOUCH_CHANNEL, nonce: 'n1', type: 'touch', part: 'head', ...extra });
  it('只收這個頻道、這個 nonce、名單內的部位', () => {
    expect(readTouchMessage(msg({}), 'n1')).toBe('head');
    expect(readTouchMessage(msg({ part: 'head_pat' }), 'n1')).toBe('head_pat');
    expect(readTouchMessage(msg({ nonce: 'other' }), 'n1')).toBeNull();
    expect(readTouchMessage(msg({ channel: 'x' }), 'n1')).toBeNull();
    expect(readTouchMessage(msg({ type: 'state' }), 'n1')).toBeNull();
    expect(readTouchMessage(msg({ part: 'lips' }), 'n1')).toBeNull();
    expect(readTouchMessage(msg({ part: 'toString' }), 'n1')).toBeNull();
    expect(readTouchMessage('head', 'n1')).toBeNull();
  });
});

describe('合句', () => {
  it('照第一次點的順序、記次數，每個部位最多計 MAX_COUNT_PER_PART 下', () => {
    let batch: TouchBatch = [];
    for (let i = 0; i < 3; i += 1) batch = addTouch(batch, 'head');
    batch = addTouch(batch, 'hand');
    batch = addTouch(batch, 'head');
    expect(batch).toEqual([['head', 4], ['hand', 1]]);
    expect(touchSentence(batch, t)).toBe('（<head>×4，又<hand>）');
    for (let i = 0; i < 50; i += 1) batch = addTouch(batch, 'hand');
    expect(batch[1][1]).toBe(MAX_COUNT_PER_PART);
  });
});

describe('looksHuman', () => {
  const now = 100_000;
  const human = { activationActive: true, activeIsFrame: true, focusEnteredCleanly: true, hasFocus: true, visible: true, parentInputAt: 0, now };
  it('框裡剛有真人操作、焦點在框上、分頁看得見、上層自己最近沒有真人操作', () => {
    expect(looksHuman(human)).toBe(true);
  });
  it('任何一項不成立都不算；上層自己在時間窗內有操作也不算（框搶焦點、使用者在輸入框打字）', () => {
    expect(looksHuman({ ...human, activationActive: false })).toBe(false);
    expect(looksHuman({ ...human, activeIsFrame: false })).toBe(false);
    expect(looksHuman({ ...human, focusEnteredCleanly: false })).toBe(false); // 框自己搶到的焦點
    expect(looksHuman({ ...human, hasFocus: false })).toBe(false);
    expect(looksHuman({ ...human, visible: false })).toBe(false);
    expect(looksHuman({ ...human, parentInputAt: now - ACTIVATION_WINDOW_MS + 1 })).toBe(false);
    expect(looksHuman({ ...human, parentInputAt: now - ACTIVATION_WINDOW_MS })).toBe(true);
  });
});

describe('stuckOnFocusEntry（被拒時提示怎麼解開）', () => {
  const now = 100_000;
  const stuck = { activationActive: true, activeIsFrame: true, focusEnteredCleanly: false, hasFocus: true, visible: true, parentInputAt: 0, now };
  it('只差焦點不是真人點進框的：成立', () => {
    expect(stuckOnFocusEntry(stuck)).toBe(true);
    expect(stuckOnFocusEntry({ ...stuck, parentInputAt: now - ACTIVATION_WINDOW_MS })).toBe(true); // 和 looksHuman 一樣用 >=
  });
  it('像真人（會收下）或還差別的條件：不成立', () => {
    expect(stuckOnFocusEntry({ ...stuck, focusEnteredCleanly: true })).toBe(false);
    expect(stuckOnFocusEntry({ ...stuck, activationActive: false })).toBe(false); // 框自己亂叫
    expect(stuckOnFocusEntry({ ...stuck, activeIsFrame: false })).toBe(false);
    expect(stuckOnFocusEntry({ ...stuck, hasFocus: false })).toBe(false);
    expect(stuckOnFocusEntry({ ...stuck, visible: false })).toBe(false);
    expect(stuckOnFocusEntry({ ...stuck, parentInputAt: now - ACTIVATION_WINDOW_MS + 1 })).toBe(false); // 剛在頁面操作：那時的真人操作可能是頁面本身的，不說明
  });
});

describe('TOUCH_WAIT_SECONDS', () => {
  it('給人看的秒數是整數，而且不短於門檻', () => {
    expect(Number.isInteger(TOUCH_WAIT_SECONDS)).toBe(true);
    expect(TOUCH_WAIT_SECONDS * 1000).toBeGreaterThanOrEqual(ACTIVATION_WINDOW_MS);
    expect((TOUCH_WAIT_SECONDS - 1) * 1000).toBeLessThan(ACTIVATION_WINDOW_MS);
  });
});

describe('recentCount', () => {
  it('只算滑動時間窗裡的', () => {
    expect(recentCount([1_000, 50_000, 59_000], 61_500)).toBe(2);
    expect(recentCount([1_000], 1_000 + TOUCH_RATE_WINDOW_MS)).toBe(0);
  });
});

describe('touchAllowedFor', () => {
  const home = { is_home: true, agent_id: 'ToukaChan', auth_level: 'Manual' };
  const ok = { session: home, selectedModel: 'toukachan', authLevel: 'Manual', incognito: false };
  it('家對話、模型是這個靈魂、Manual 或 Auto、沒開深入研究才開放', () => {
    expect(touchAllowedFor(ok)).toBe(true);
    expect(touchAllowedFor({ ...ok, authLevel: 'Auto', session: { ...home, auth_level: 'Auto' } })).toBe(true);
    expect(touchAllowedFor({ ...ok, session: { ...home, auth_level: undefined } })).toBe(true);
  });
  it('子對話、舊家、無痕、群聊、別的模型、YOLO（畫面或存檔）、深入研究、沒有靈魂都不開放', () => {
    expect(touchAllowedFor({ ...ok, session: { ...home, is_home: false } })).toBe(false);
    expect(touchAllowedFor({ ...ok, session: { ...home, is_old_home: true } })).toBe(false);
    expect(touchAllowedFor({ ...ok, incognito: true })).toBe(false);
    expect(touchAllowedFor({ ...ok, selectedModel: 'ToukaGroup', session: { ...home, agent_id: 'ToukaGroup' } })).toBe(false);
    expect(touchAllowedFor({ ...ok, selectedModel: 'OtherSoul' })).toBe(false);
    expect(touchAllowedFor({ ...ok, authLevel: 'YOLO' })).toBe(false);
    expect(touchAllowedFor({ ...ok, session: { ...home, auth_level: 'YOLO' } })).toBe(false);
    expect(touchAllowedFor({ ...ok, session: { ...home, deepResearch: true } })).toBe(false);
    expect(touchAllowedFor({ ...ok, session: { ...home, mcpDispatcher: true } })).toBe(false);
    expect(touchAllowedFor({ ...ok, session: { ...home, agent_id: null } })).toBe(false);
    expect(touchAllowedFor({ ...ok, session: undefined })).toBe(false);
  });
});
