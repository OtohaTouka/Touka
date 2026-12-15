/**
 * ADR-0348 修訂 B2：ChatProvider 給點擊用的送出口。開放的對話、固定句子的送出（不帶附件、不動輸入框、
 * 不附預覽結果）、送出進行中旗標、打字送出歸零，以及上層自己的操作時間。
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { act, fireEvent, renderHook } from '@testing-library/react';
import { resetTouchStreak, useChatTouchPort, useChatTouchPortSync } from '../useChatTouchPort';
import { useInterjectionStore, type QueuedInterjection } from '@/lib/chat/interjectionStore';

const QUEUED: QueuedInterjection = { id: 'i1', text: 'wait', urgent: false, status: 'queued', created_at: 1 };
import type { Session } from '@/lib/types';
import { ACTIVATION_WINDOW_MS } from '@/lib/artifacts/chatTouch';

const NOW = 1_000_000;
const home: Session = { id: 's1', title: 't', messages: [], updatedAt: 1, is_home: true, agent_id: 'ToukaChan', auth_level: 'Manual' };
let sendStream: ReturnType<typeof vi.fn>;
let release: () => void;

type Props = Parameters<typeof useChatTouchPortSync>[0];
const props = (over: Partial<Props> = {}): Props => ({
  sessionId: 's1', session: home, selectedModel: 'ToukaChan', authLevel: 'Manual', incognito: false, isSending: false,
  sendStream: sendStream as unknown as Props['sendStream'], ...over,
});
function renderPort(over: Partial<Props> = {}) {
  return renderHook((p: Props) => useChatTouchPortSync(p), { initialProps: props(over) });
}
const port = () => useChatTouchPort.getState();

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(NOW);
  sendStream = vi.fn(() => new Promise<void>((resolve) => { release = resolve; }));
  useChatTouchPort.setState({ touchAllowed: false, sendFixed: null, parentInputAt: 0, focusEntry: null, sentAt: [], streak: 0, inFlight: 0 });
  useInterjectionStore.setState({ bySession: {} });
});
afterEach(() => vi.useRealTimers());

describe('開放的對話', () => {
  it('照目前的對話算；變成不開放就改；卸載後收回送出口', () => {
    const view = renderPort();
    expect(port().touchAllowed).toBe(true);
    expect(port().sendFixed).toBeTypeOf('function');
    view.rerender(props({ authLevel: 'YOLO' }));
    expect(port().touchAllowed).toBe(false);
    view.unmount();
    expect(port()).toMatchObject({ touchAllowed: false, sendFixed: null });
  });
});

describe('sendFixed', () => {
  it('送出固定句子：不帶附件、不動輸入框、不附預覽結果；送出進行中旗標涵蓋到送完，不歸零連續次數', async () => {
    useChatTouchPort.setState({ streak: 2 });
    renderPort();
    let ok = false;
    act(() => { ok = port().sendFixed!('s1', '（摸了摸妳的頭）'); });
    expect(ok).toBe(true);
    expect(sendStream).toHaveBeenCalledWith('（摸了摸妳的頭）', null, undefined, undefined, undefined, { skipArtifactChecks: true, origin: 'touch' });
    expect(port().inFlight).toBe(1);
    await act(async () => { release(); });
    expect(port()).toMatchObject({ inFlight: 0, streak: 2 });
  });

  it.each<[string, Partial<Props> | null, () => void]>([
    ['不是目前的對話', { sessionId: 's2' }, () => {}],
    ['正在送', { isSending: true }, () => {}],
    ['送出進行中', null, () => useChatTouchPort.setState({ inFlight: 1 })],
    ['有排著的插話', null, () => useInterjectionStore.setState({ bySession: { s1: [QUEUED] } })],
    ['模式是 YOLO', { authLevel: 'YOLO' }, () => {}],
    ['開了深入研究', { session: { ...home, deepResearch: true } }, () => {}],
    ['開了 MCP 動態掛載', { session: { ...home, mcpDispatcher: true } }, () => {}],
  ])('%s → false，不送', (_name, over, change) => {
    renderPort(over ?? {});
    change();
    let ok = true;
    act(() => { ok = useChatTouchPort.getState().sendFixed!('s1', 'x'); });
    expect(ok).toBe(false);
    expect(sendStream).not.toHaveBeenCalled();
  });
});

describe('trackSend（打字送出）', () => {
  it('送出進行中旗標從進入到回來，丟出錯誤也會收回；連續次數只由 resetTouchStreak 歸零', async () => {
    useChatTouchPort.setState({ streak: 4 });
    const { result } = renderPort();
    let finish: () => void = () => {};
    let pending: Promise<void> = Promise.resolve();
    act(() => { pending = result.current(() => new Promise<void>((resolve) => { finish = resolve; })); });
    expect(port()).toMatchObject({ streak: 4, inFlight: 1 });
    await act(async () => { finish(); await pending; });
    expect(port().inFlight).toBe(0);
    await act(async () => { await expect(result.current(() => Promise.reject(new Error('x')))).rejects.toThrow('x'); });
    expect(port().inFlight).toBe(0);
    resetTouchStreak();
    expect(port().streak).toBe(0);
  });
});

describe('上層自己的操作', () => {
  it('鍵盤、輸入法、滑鼠、指標、觸控都記下時間；卸載後不再記', () => {
    const view = renderPort();
    const events: Array<[string, () => void]> = [
      ['keydown', () => fireEvent.keyDown(document.body, { key: 'a' })],
      ['mousedown', () => fireEvent.mouseDown(document.body)],
      ['pointerdown', () => fireEvent.pointerDown(document.body)],
      ['pointerup', () => fireEvent.pointerUp(document.body)],
      ['touchend', () => fireEvent.touchEnd(document.body)],
      ['beforeinput', () => fireEvent(document.body, new Event('beforeinput', { bubbles: true }))],
      ['compositionend', () => fireEvent.compositionEnd(document.body)],
    ];
    for (const [name, fire] of events) {
      useChatTouchPort.setState({ parentInputAt: 0 });
      act(fire);
      expect([name, port().parentInputAt]).toEqual([name, NOW]);
    }
    view.unmount();
    useChatTouchPort.setState({ parentInputAt: 0 });
    fireEvent.keyDown(document.body, { key: 'a' });
    expect(port().parentInputAt).toBe(0);
  });
});

describe('焦點怎麼進框的', () => {
  it('上層失去焦點時有真人操作、上層自己 5.5 秒內沒操作，才記下焦點進了哪裡；回到上層就清掉', () => {
    const view = renderPort();
    const frame = document.createElement('iframe');
    document.body.appendChild(frame);
    let active = true;
    Object.defineProperty(navigator, 'userActivation', { configurable: true, get: () => ({ isActive: active }) });
    Object.defineProperty(document, 'activeElement', { configurable: true, get: () => frame });
    try {
      useChatTouchPort.setState({ parentInputAt: NOW - ACTIVATION_WINDOW_MS });
      act(() => { fireEvent.blur(window); }); // 真人點框
      expect(port().focusEntry).toBe(frame);
      act(() => { fireEvent.focus(window); });
      expect(port()).toMatchObject({ focusEntry: null, parentInputAt: NOW }); // 回到上層也算一次上層操作
      act(() => { fireEvent.blur(window); }); // 框 parent.focus() 彈回上層、馬上再搶回：不算乾淨
      expect(port().focusEntry).toBeNull();
      useChatTouchPort.setState({ parentInputAt: NOW - ACTIVATION_WINDOW_MS });
      active = false; // 框自己 focus()：沒有真人操作
      act(() => { fireEvent.blur(window); });
      expect(port().focusEntry).toBeNull();
      active = true;
      useChatTouchPort.setState({ parentInputAt: NOW - 50 }); // 點了上層、框馬上搶回焦點
      act(() => { fireEvent.blur(window); });
      expect(port().focusEntry).toBeNull();
      view.unmount(); // 卸載後不再記
      useChatTouchPort.setState({ parentInputAt: 0 });
      fireEvent.blur(window);
      expect(port().focusEntry).toBeNull();
    } finally {
      Reflect.deleteProperty(document, 'activeElement');
      Reflect.deleteProperty(navigator, 'userActivation');
      frame.remove();
    }
  });
});
