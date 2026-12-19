/**
 * ADR-0339：框送來的訊息格式、狀態、換頁判斷與送出上限（純函式）。
 */
import { describe, it, expect } from 'vitest';
import {
  buildSentReports,
  CHECK_CHANNEL,
  clip,
  keptUp,
  MAX_FRAME_PROBLEM_CHARS,
  MAX_FRAME_PROBLEMS,
  MAX_PROBLEM_CHARS,
  MAX_RUN_CHARS,
  MAX_SENT_ITEMS,
  MAX_SENT_PROBLEMS,
  MAX_TITLE_CHARS,
  newCheckNonce,
  readFrameMessage,
  RELOAD_HELLO_WAIT_MS,
  REPORT_DELAY_MS,
  REPORT_TIMEOUT_MS,
  statusFromProblems,
  type ArtifactRenderReport,
} from '../renderCheck';

const NONCE = 'n1';
const msg = (extra: Record<string, unknown>) => ({ channel: CHECK_CHANNEL, nonce: NONCE, run: 'r1', ...extra });

describe('readFrameMessage', () => {
  it('問題陣列只看前 MAX_FRAME_PROBLEMS 筆（先截再挑字串，很大的陣列不會整個掃）', () => {
    const problems = [...Array(MAX_FRAME_PROBLEMS).fill(1), 'late'];
    expect(readFrameMessage(msg({ type: 'report', problems }), NONCE))
      .toEqual({ type: 'report', run: 'r1', problems: [] });
  });

  it('很長的文字照 code point 截斷，剛好在上限的不截', () => {
    expect(clip('😀'.repeat(50), 5)).toBe('😀😀😀😀…');
    expect(clip('ab'.repeat(30), 10)).toBe('abababab' + 'a…');
    expect(clip('a'.repeat(9) + '😀', 10)).toBe('a'.repeat(9) + '😀');
  });

  it('收「我在」與回報', () => {
    expect(readFrameMessage(msg({ type: 'hello' }), NONCE)).toEqual({ type: 'hello', run: 'r1' });
    expect(readFrameMessage(msg({ type: 'report', problems: ['a'] }), NONCE))
      .toEqual({ type: 'report', run: 'r1', problems: ['a'] });
  });

  it.each([
    ['別的 nonce', msg({ type: 'hello', nonce: 'other' })],
    ['別的頻道', msg({ type: 'hello', channel: 'mermaid' })],
    ['沒有 run', msg({ type: 'hello', run: '' })],
    ['run 不是字串', msg({ type: 'hello', run: 3 })],
    ['run 太長', msg({ type: 'hello', run: 'x'.repeat(MAX_RUN_CHARS + 1) })],
    ['不認得的種類', msg({ type: 'ok' })],
    ['回報沒有問題清單', msg({ type: 'report', problems: 'x' })],
    ['不是物件', 'hello'],
    ['null', null],
  ])('%s → 不收', (_name, data) => {
    expect(readFrameMessage(data, NONCE)).toBeNull();
  });

  it('問題清單只留字串，先設上限再收', () => {
    const many = Array.from({ length: MAX_FRAME_PROBLEMS + 5 }, (_, i) => `p${i}`);
    const parsed = readFrameMessage(msg({ type: 'report', problems: [1, null, ...many, 'x'.repeat(5000)] }), NONCE);
    expect(parsed?.type).toBe('report');
    if (parsed?.type !== 'report') return;
    expect(parsed.problems).toHaveLength(MAX_FRAME_PROBLEMS - 2); // 前兩筆不是字串，也佔名額
    expect(parsed.problems[0]).toBe('p0');
    const long = readFrameMessage(msg({ type: 'report', problems: ['x'.repeat(5000)] }), NONCE);
    expect(long?.type === 'report' && Array.from(long.problems[0]).length).toBe(MAX_FRAME_PROBLEM_CHARS);
  });
});

describe('狀態與換頁判斷', () => {
  it('有問題是出錯、空的是沒有錯誤、沒有回報是沒能檢查；不信回報說自己成功', () => {
    expect(statusFromProblems(['x'])).toBe('error');
    expect(statusFromProblems([])).toBe('ok');
    expect(statusFromProblems(null)).toBe('unchecked');
  });

  it('執行次數跟得上 load 次數就不是換頁', () => {
    expect(keptUp(1, 1)).toBe(true);
    expect(keptUp(2, 2)).toBe(true); // 成品自己重新載入
    expect(keptUp(2, 1)).toBe(false); // 多一次 load、沒有新的執行
    expect(keptUp(1, 0)).toBe(false); // 「我在」還沒到，要等
  });

  it('等「我在」的時間和回報延遲無關，也比等回報的上限短', () => {
    expect(RELOAD_HELLO_WAIT_MS).toBeLessThan(REPORT_TIMEOUT_MS);
    expect(REPORT_DELAY_MS).toBeLessThan(REPORT_TIMEOUT_MS);
    expect(RELOAD_HELLO_WAIT_MS).toBeGreaterThanOrEqual(1000);
  });

  it('nonce 每次都不同', () => {
    const a = newCheckNonce();
    expect(a).toMatch(/^[0-9a-f]{32}$/);
    expect(newCheckNonce()).not.toBe(a);
  });
});

describe('送出內容', () => {
  const report = (n: number): ArtifactRenderReport => ({
    kind: 'web', title: `T${n}`, status: 'error', problems: ['a', 'b', 'c', 'd'],
  });

  it('沒有結果就不送', () => {
    expect(buildSentReports([])).toBeUndefined();
  });

  it('最多 5 筆，其餘算進 more；問題最多 3 則', () => {
    const sent = buildSentReports(Array.from({ length: MAX_SENT_ITEMS + 2 }, (_, i) => report(i)));
    expect(sent?.items.map((i) => i.title)).toEqual(['T0', 'T1', 'T2', 'T3', 'T4']);
    expect(sent?.more).toBe(2);
    expect(sent?.items[0].problems).toHaveLength(MAX_SENT_PROBLEMS);
  });

  it('截斷照 code point，不會把 emoji 切成一半', () => {
    const title = '😀'.repeat(MAX_TITLE_CHARS + 3);
    const sent = buildSentReports([{ kind: 'react', title, status: 'error', problems: ['😀'.repeat(200)] }]);
    const [item] = sent?.items ?? [];
    expect(Array.from(item.title)).toHaveLength(MAX_TITLE_CHARS);
    expect(item.title.endsWith('…')).toBe(true);
    expect(Array.from(item.problems[0])).toHaveLength(MAX_PROBLEM_CHARS);
    expect(item.problems[0]).not.toMatch(/[\uD800-\uDBFF](?![\uDC00-\uDFFF])/);
    expect(clip('abc', 3)).toBe('abc');
  });
});
