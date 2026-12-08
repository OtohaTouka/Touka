/**
 * ADR-0348 修訂 B2：成品框送回的點擊。部位名單固定、句子由頁面寫死；真人判斷、合併、次數上限、開放的對話。
 * 2026-12-08 修訂：部位細分成 17 個，舊名照樣收、換成新名。
 */
import { describe, it, expect } from 'vitest';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import zhTW from '@/locales/zh-TW/translation.json';
import en from '@/locales/en/translation.json';
import {
  ACTIVATION_WINDOW_MS, addTouch, CHAT_TOUCH_CHANNEL, looksHuman, MAX_COUNT_PER_PART, readTouchMessage,
  recentCount, stuckOnFocusEntry, TOUCH_RATE_WINDOW_MS, TOUCH_WAIT_SECONDS, touchAllowedFor, touchSentence, type TouchBatch,
} from '../chatTouch';

/** 2026-12-08 起的 17 個部位，不分左右；hair 含額頭，就是摸頭。 */
const PARTS = [
  'hair', 'cheek', 'eye', 'nose', 'mouth', 'neck', 'shoulder', 'upper_arm', 'forearm', 'hand',
  'upper_chest', 'chest', 'belly', 'crotch', 'thigh', 'calf', 'foot',
];

const t = (key: string, o?: Record<string, unknown>) =>
  key === 'chat.touch.times' ? `${o?.action}×${o?.count}`
    : key === 'chat.touch.joiner' ? '，又'
      : key === 'chat.touch.sentence' ? `（${o?.actions}）`
        : key.replace('chat.touch.part.', '<') + '>';

describe('readTouchMessage', () => {
  const msg = (extra: Record<string, unknown>) => ({ channel: CHAT_TOUCH_CHANNEL, nonce: 'n1', type: 'touch', part: 'hair', ...extra });
  it('只收這個頻道、這個 nonce、名單內的部位', () => {
    for (const part of PARTS) expect(readTouchMessage(msg({ part }), 'n1')).toBe(part);
    expect(readTouchMessage(msg({ nonce: 'other' }), 'n1')).toBeNull();
    expect(readTouchMessage(msg({ channel: 'x' }), 'n1')).toBeNull();
    expect(readTouchMessage(msg({ type: 'state' }), 'n1')).toBeNull();
    expect(readTouchMessage(msg({ part: 'lips' }), 'n1')).toBeNull();
    expect(readTouchMessage(msg({ part: 'Hair' }), 'n1')).toBeNull();
    for (const part of ['toString', '__proto__', 'constructor', 'hasOwnProperty']) {
      expect(readTouchMessage(msg({ part }), 'n1')).toBeNull();
    }
    expect(readTouchMessage(msg({ part: ['hair'] }), 'n1')).toBeNull();
    expect(readTouchMessage('hair', 'n1')).toBeNull();
  });
  it('2026-12-08 以前的舊名照樣收、換成新名：已經寫好的成品不壞', () => {
    expect(readTouchMessage(msg({ part: 'head' }), 'n1')).toBe('hair');
    expect(readTouchMessage(msg({ part: 'head_pat' }), 'n1')).toBe('hair');
    expect(readTouchMessage(msg({ part: 'face' }), 'n1')).toBe('cheek');
    expect(readTouchMessage(msg({ part: 'body' }), 'n1')).toBe('belly');
  });
});

describe('部位的句子', () => {
  it('程式裡的名單就是這 17 個（以後加部位，這裡和兩個語言檔要一起加，不然句子會送出鍵名）', () => {
    const source = readFileSync(resolve(__dirname, '../chatTouch.ts'), 'utf8');
    const list = source.match(/const TOUCH_PARTS = \[([^\]]*)\] as const/)?.[1] ?? '';
    expect([...list.matchAll(/'([a-z_]+)'/g)].map((m) => m[1])).toEqual(PARTS);
  });
  it('17 個部位在 zh-TW 與 en 都有句子，翻譯檔不留舊名', () => {
    for (const locale of [zhTW, en]) {
      expect(Object.keys(locale.chat.touch.part).sort()).toEqual([...PARTS].sort());
    }
  });
  it('頭髮（含額頭）就是摸頭', () => {
    expect(zhTW.chat.touch.part.hair).toBe('摸了摸妳的頭');
    expect(en.chat.touch.part.hair).toBe('stroked your head');
  });
  it('舊名換成新名後算同一個部位，合在一起記次數', () => {
    let batch: TouchBatch = [];
    for (const old of ['head', 'head_pat', 'hair']) {
      const part = readTouchMessage({ channel: CHAT_TOUCH_CHANNEL, nonce: 'n1', type: 'touch', part: old }, 'n1');
      if (part) batch = addTouch(batch, part);
    }
    expect(batch).toEqual([['hair', 3]]);
  });
});

describe('合句', () => {
  it('照第一次點的順序、記次數，每個部位最多計 MAX_COUNT_PER_PART 下', () => {
    let batch: TouchBatch = [];
    for (let i = 0; i < 3; i += 1) batch = addTouch(batch, 'hair');
    batch = addTouch(batch, 'hand');
    batch = addTouch(batch, 'hair');
    expect(batch).toEqual([['hair', 4], ['hand', 1]]);
    expect(touchSentence(batch, t)).toBe('（<hair>×4，又<hand>）');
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
