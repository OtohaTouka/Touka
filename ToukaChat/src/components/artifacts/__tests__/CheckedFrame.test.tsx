/**
 * ADR-0339：預覽框的檢查結果與換頁判斷。jsdom 不會真的載入 srcdoc，這裡自己發 load 與框的訊息。
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { act, fireEvent, render, screen } from '@testing-library/react';
import { CheckedFrame } from '../CheckedFrame';
import type { CheckTarget } from '@/hooks/useArtifactRenderReport';
import { CHECK_CHANNEL, MAX_FRAME_RUNS, RELOAD_HELLO_WAIT_MS, REPORT_TIMEOUT_MS } from '@/lib/artifacts/renderCheck';
import { clearRenderChecks, renderChecksBefore } from '@/lib/artifacts/renderCheckResults';
import type { TreeHistory } from '@/lib/tree_history';
import { useChatSignal } from '@/hooks/useChatSignal';
import { buildChatSignalMessage } from '@/lib/artifacts/chatSignal';

vi.mock('react-i18next', () => ({
  useTranslation: () => ({ t: (k: string, o?: { count?: number }) => (o?.count !== undefined ? `${k}:${o.count}` : k) }),
}));

const BOUND: CheckTarget = { nodeId: 'a1', kind: 'web', title: 'Page', content: '<p>x</p>', sessionId: 's1' };
let nonces: string[] = [];
const build = (nonce: string) => { nonces.push(nonce); return `<p>${nonce}</p>`; };

function setup(target: CheckTarget = BOUND, docKey = 'k1') {
  const view = render(<CheckedFrame title="Web Artifact" target={target} docKey={docKey} build={build} />);
  const frame = () => screen.queryByTitle('Web Artifact') as HTMLIFrameElement | null;
  const send = (data: Record<string, unknown>, source: Window | null = frame()?.contentWindow ?? null) =>
    act(() => { window.dispatchEvent(new MessageEvent('message', { data: { channel: CHECK_CHANNEL, nonce: nonces.at(-1), ...data }, source })); });
  const hello = (run: string) => send({ type: 'hello', run });
  const report = (run: string, problems: string[]) => send({ type: 'report', run, problems });
  const load = () => act(() => { fireEvent.load(frame() as HTMLIFrameElement); });
  const status = () => screen.getByRole('status').textContent;
  return { view, frame, send, hello, report, load, status };
}

const replyTree = {
  messages: {
    a1: { id: 'a1', parentId: null, role: 'assistant', content: '', childrenIds: ['u2'], timestamp: 1 },
    u2: { id: 'u2', parentId: 'a1', role: 'user', content: '', childrenIds: [], timestamp: 2 },
  },
  currentId: 'u2',
} as TreeHistory;

beforeEach(() => {
  nonces = [];
  clearRenderChecks();
  vi.useFakeTimers();
});
afterEach(() => vi.useRealTimers());

describe('CheckedFrame', () => {
  it('框的內容在掛上前就設好；回報沒有問題 → 沒有錯誤，並記下結果', () => {
    const f = setup();
    expect(f.frame()?.getAttribute('srcdoc')).toBe(`<p>${nonces[0]}</p>`);
    expect(f.status()).toBe('artifacts.check.checking');
    f.hello('r1');
    f.load();
    f.report('r1', []);
    expect(f.status()).toBe('artifacts.check.ok');
    expect(renderChecksBefore(replyTree, 'u2', { group: false, incognito: false })?.items).toEqual([
      { kind: 'web', title: 'Page', status: 'ok', problems: [] },
    ]);
  });

  it('回報有問題 → 出錯，問題放在提示裡', () => {
    const f = setup();
    f.hello('r1');
    f.load();
    f.report('r1', ['ReferenceError: x']);
    expect(f.status()).toBe('artifacts.check.error:1');
    expect(screen.getByRole('status').getAttribute('title')).toBe('ReferenceError: x');
  });

  it('別的框、別的 nonce、別次執行的回報都不收', () => {
    const f = setup();
    f.hello('r1');
    f.load();
    f.send({ type: 'report', run: 'r1', problems: ['fake'] }, window);
    f.send({ type: 'report', run: 'r1', problems: ['fake'], nonce: 'other' });
    f.report('r-other', ['fake']);
    expect(f.status()).toBe('artifacts.check.checking');
  });

  it('同一次執行只收第一則回報', () => {
    const f = setup();
    f.hello('r1');
    f.load();
    f.report('r1', []);
    f.report('r1', ['later']);
    expect(f.status()).toBe('artifacts.check.ok');
  });

  it('一直送新的「我在」（超過 MAX_FRAME_RUNS 次）→ 之後都不理，算沒能檢查', () => {
    const f = setup();
    f.load();
    for (let i = 0; i <= MAX_FRAME_RUNS; i += 1) f.hello(`r${i}`);
    expect(f.status()).toBe('artifacts.check.unchecked');
    f.report(`r${MAX_FRAME_RUNS}`, []);
    expect(f.status()).toBe('artifacts.check.unchecked');
  });

  it('自己重新載入超過 MAX_FRAME_RUNS 次之後再 load，不算換頁（之後都不理）', () => {
    const f = setup();
    for (let i = 0; i <= MAX_FRAME_RUNS; i += 1) { f.hello(`r${i}`); f.load(); }
    expect(f.status()).toBe('artifacts.check.unchecked');
    f.load();
    act(() => { vi.advanceTimersByTime(RELOAD_HELLO_WAIT_MS); });
    expect(f.frame()).not.toBeNull();
    expect(f.status()).toBe('artifacts.check.unchecked');
  });

  it('到上限時，等待中的換頁判斷也取消', () => {
    const f = setup();
    for (let i = 0; i <= MAX_FRAME_RUNS + 1; i += 1) f.load();
    for (let i = 0; i <= MAX_FRAME_RUNS; i += 1) f.hello(`r${i}`);
    act(() => { vi.advanceTimersByTime(RELOAD_HELLO_WAIT_MS); });
    expect(f.frame()).not.toBeNull();
    expect(f.status()).toBe('artifacts.check.unchecked');
  });

  it('等不到回報 → 沒能檢查', () => {
    const f = setup();
    f.hello('r1');
    f.load();
    act(() => { vi.advanceTimersByTime(REPORT_TIMEOUT_MS); });
    expect(f.status()).toBe('artifacts.check.unchecked');
  });

  it('多一次 load、沒有新的執行 → 換頁：移除框、說明原因、記成中性結果', () => {
    const f = setup();
    f.hello('r1');
    f.load();
    f.report('r1', []);
    f.load(); // 成品跳到別的網址
    act(() => { vi.advanceTimersByTime(RELOAD_HELLO_WAIT_MS); });
    expect(f.frame()).toBeNull();
    expect(screen.getByText('artifacts.check.navigated_notice')).toBeTruthy();
    expect(f.status()).toBe('artifacts.check.navigated');
    expect(renderChecksBefore(replyTree, 'u2', { group: false, incognito: false })?.items[0].status).toBe('navigated');
  });

  it('成品自己重新載入（新的執行先到或稍後到）→ 不算換頁，重新檢查', () => {
    const f = setup();
    f.hello('r1');
    f.load();
    f.report('r1', []);
    f.hello('r2'); // 新的執行先到
    f.load();
    act(() => { vi.advanceTimersByTime(RELOAD_HELLO_WAIT_MS); });
    expect(f.frame()).not.toBeNull();
    expect(f.status()).toBe('artifacts.check.checking');
    f.report('r1', ['舊的執行'] );
    f.report('r2', ['restart failed']);
    expect(f.status()).toBe('artifacts.check.error:1');

    f.load(); // 再重新載入一次，這次「我在」晚一點才到
    act(() => { vi.advanceTimersByTime(RELOAD_HELLO_WAIT_MS - 100); });
    f.hello('r3');
    act(() => { vi.advanceTimersByTime(200); });
    expect(f.frame()).not.toBeNull();
  });

  it('第一次 load 比「我在」早到也不算換頁', () => {
    const f = setup();
    f.load();
    act(() => { vi.advanceTimersByTime(RELOAD_HELLO_WAIT_MS - 100); });
    f.hello('r1');
    act(() => { vi.advanceTimersByTime(200); });
    expect(f.frame()).not.toBeNull();
  });

  it('框的內容換了（FIT／SIZE）→ 新的 nonce、重新計數，不算換頁；舊 nonce 的回報不收', () => {
    const f = setup();
    f.hello('r1');
    f.load();
    f.report('r1', []);
    const first = nonces.at(-1);
    f.view.rerender(<CheckedFrame title="Web Artifact" target={BOUND} docKey="k2" build={build} />);
    expect(nonces.at(-1)).not.toBe(first);
    expect(f.status()).toBe('artifacts.check.checking');
    f.send({ type: 'report', run: 'r1', problems: ['舊的'], nonce: first });
    f.hello('r9');
    f.load();
    act(() => { vi.advanceTimersByTime(RELOAD_HELLO_WAIT_MS); });
    expect(f.frame()).not.toBeNull();
    f.report('r9', []);
    expect(f.status()).toBe('artifacts.check.ok');
  });

  it('串流中（還沒綁到回覆）不記結果、不判斷換頁', () => {
    const f = setup({ ...BOUND, nodeId: undefined });
    f.hello('r1');
    f.load();
    f.report('r1', ['x']);
    f.load();
    act(() => { vi.advanceTimersByTime(RELOAD_HELLO_WAIT_MS); });
    expect(f.frame()).not.toBeNull();
    expect(renderChecksBefore(replyTree, 'u2', { group: false, incognito: false })).toBeUndefined();
  });

  it('解析時就跳走（已知限制）：跳過去的頁面用掉了這次 load，偵測不到換頁', () => {
    const f = setup();
    f.hello('r1'); // 回報程式先跑、送了「我在」，成品接著在解析時就跳走
    f.load(); // 這次 load 是跳過去的頁面
    act(() => { vi.advanceTimersByTime(RELOAD_HELLO_WAIT_MS); });
    expect(f.frame()).not.toBeNull();
  });
});

// ADR-0348：這次執行說了「我在」之後，才把對話狀態與表情送進框；load 沒跟上（可能換頁）就停
describe('CheckedFrame 送對話狀態', () => {
  beforeEach(() => { useChatSignal.setState({ state: 'idle', emotion: 'neutral', sessionId: 's1' }); });

  function watch(f: ReturnType<typeof setup>) {
    const post = vi.spyOn(f.frame()!.contentWindow!, 'postMessage');
    const signals = () => post.mock.calls.map(([data, target]) => ({ data, target }));
    return { post, signals };
  }

  it('「我在」之前不送；之後送目前的狀態（目標只能是 *）；值變了重送、沒變不送', () => {
    const f = setup();
    const { post, signals } = watch(f);
    expect(post).not.toHaveBeenCalled();
    f.hello('r1');
    expect(signals()).toEqual([{ data: buildChatSignalMessage(nonces.at(-1)!, { state: 'idle', emotion: 'neutral' }), target: '*' }]);
    act(() => { useChatSignal.setState({ state: 'thinking' }); });
    expect(signals().at(-1)?.data).toMatchObject({ state: 'thinking', emotion: 'neutral' });
    const count = post.mock.calls.length;
    f.load();
    act(() => { useChatSignal.setState({ state: 'thinking', emotion: 'neutral' }); });
    expect(post.mock.calls.length).toBe(count);
  });

  it('load 沒跟上（可能換到別的網址）就停；新的「我在」來了才重送', () => {
    const f = setup();
    const { post, signals } = watch(f);
    f.hello('r1');
    f.load();
    f.load(); // 多一次 load、還沒有新的執行
    const count = post.mock.calls.length;
    act(() => { useChatSignal.setState({ state: 'replying', emotion: 'happy' }); });
    expect(post.mock.calls.length).toBe(count);
    f.hello('r2'); // 成品自己重新載入：新的執行
    expect(signals().at(-1)?.data).toMatchObject({ state: 'replying', emotion: 'happy' });
  });

  it('框的內容換了（新的 nonce）或一直送新的「我在」超過上限：都停，前者等新的「我在」才送', () => {
    const f = setup();
    const { post, signals } = watch(f);
    f.hello('r1');
    f.view.rerender(<CheckedFrame title="Web Artifact" target={BOUND} docKey="k2" build={build} />);
    const count = post.mock.calls.length;
    act(() => { useChatSignal.setState({ state: 'thinking' }); });
    expect(post.mock.calls.length).toBe(count);
    f.hello('r2');
    expect(signals().at(-1)?.data).toMatchObject({ nonce: nonces.at(-1), state: 'thinking' });

    for (let i = 0; i < MAX_FRAME_RUNS; i += 1) f.hello(`spam${i}`);
    const after = post.mock.calls.length;
    act(() => { useChatSignal.setState({ state: 'replying' }); });
    expect(post.mock.calls.length).toBe(after);
  });

  it('成品不是目前這段對話的（例如切到正在送的對話）就不送；切回來才送', () => {
    act(() => { useChatSignal.setState({ sessionId: 's2' }); });
    const f = setup();
    const { post, signals } = watch(f);
    f.hello('r1');
    act(() => { useChatSignal.setState({ state: 'thinking' }); });
    expect(post).not.toHaveBeenCalled();
    act(() => { useChatSignal.setState({ sessionId: 's1' }); });
    expect(signals().at(-1)?.data).toMatchObject({ state: 'thinking' });
  });
});
