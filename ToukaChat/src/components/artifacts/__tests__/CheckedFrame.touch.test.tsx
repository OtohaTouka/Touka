/**
 * ADR-0348 修訂 B2：成品框把「點了哪個部位」送回對話。jsdom 不會真的載入 srcdoc，也沒有真人操作，
 * 這裡自己發框的訊息、假造 userActivation／焦點／分頁狀態，用假計時器走時間。
 */
import { describe, it, expect, vi, beforeEach, afterEach, type Mock } from 'vitest';
import { act, fireEvent, render, screen } from '@testing-library/react';
import { CheckedFrame } from '../CheckedFrame';
import type { CheckTarget } from '@/hooks/useArtifactRenderReport';
import { CHECK_CHANNEL } from '@/lib/artifacts/renderCheck';
import { useChatSignal } from '@/hooks/useChatSignal';
import { useChatTouchPort } from '@/hooks/useChatTouchPort';
import { getSystemEpoch } from '@/lib/time_utils';
import { useInterjectionStore, type QueuedInterjection } from '@/lib/chat/interjectionStore';
import { ACTIVATION_WINDOW_MS, CHAT_TOUCH_CHANNEL, MAX_TOUCH_PER_MINUTE, TOUCH_MERGE_MS, TOUCH_STREAK_LIMIT } from '@/lib/artifacts/chatTouch';

vi.mock('react-i18next', () => ({ useTranslation: () => ({ t: (k: string) => k }) }));

const QUEUED: QueuedInterjection = { id: 'i1', text: 'wait', urgent: false, status: 'queued', created_at: 1 };
const TARGET: CheckTarget = { nodeId: 'a1', kind: 'web', title: 'Page', content: '<p>x</p>', sessionId: 's1' };
let nonces: string[] = [];
const build = (nonce: string) => { nonces.push(nonce); return `<p>${nonce}</p>`; };
let send: Mock<(sessionId: string, text: string) => boolean>;
let activation = true;
let focusedFrame = true;
let visibility: DocumentVisibilityState = 'visible';

function setup(target: CheckTarget = TARGET) {
  const view = render(<CheckedFrame title="Web Artifact" target={target} docKey="k1" build={build} />);
  const rerender = (next: CheckTarget, docKey = 'k1') => view.rerender(<CheckedFrame title="Web Artifact" target={next} docKey={docKey} build={build} />);
  const frame = () => screen.queryByTitle('Web Artifact') as HTMLIFrameElement | null;
  useChatTouchPort.setState({ focusEntry: frame() }); // 焦點是真人點進這個框的
  Object.defineProperty(document, 'activeElement', { configurable: true, get: () => (focusedFrame ? frame() : document.body) });
  const post = (data: Record<string, unknown>, source: Window | null = frame()?.contentWindow ?? null) =>
    act(() => { window.dispatchEvent(new MessageEvent('message', { data: { nonce: nonces.at(-1), ...data }, source })); });
  post({ channel: CHECK_CHANNEL, type: 'hello', run: 'r1' }); // liveRun
  const touch = (part: string, source?: Window | null) => post({ channel: CHAT_TOUCH_CHANNEL, type: 'touch', part }, source);
  const wait = (ms: number) => act(() => { vi.advanceTimersByTime(ms); });
  const toggle = () => screen.queryByRole('switch');
  const turnOn = () => { fireEvent.click(toggle()!); wait(ACTIVATION_WINDOW_MS); };
  return { frame, post, touch, wait, toggle, turnOn, rerender, unmount: view.unmount };
}

beforeEach(() => {
  vi.useFakeTimers();
  nonces = [];
  activation = true;
  focusedFrame = true;
  visibility = 'visible';
  useChatSignal.setState({ state: 'idle', emotion: 'neutral', sessionId: 's1' });
  useInterjectionStore.setState({ bySession: {} });
  send = vi.fn(() => true);
  useChatTouchPort.setState({ touchAllowed: true, sendFixed: send, parentInputAt: 0, sentAt: [], streak: 0, inFlight: 0 });
  Object.defineProperty(navigator, 'userActivation', { configurable: true, get: () => ({ isActive: activation }) });
  Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => visibility });
  vi.spyOn(document, 'hasFocus').mockReturnValue(true);
});
afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
  for (const key of ['activeElement', 'visibilityState']) Reflect.deleteProperty(document, key);
  Reflect.deleteProperty(navigator, 'userActivation');
});

describe('開關', () => {
  it('預設關閉；關著時點擊不送', () => {
    const f = setup();
    expect(f.toggle()?.getAttribute('aria-checked')).toBe('false');
    f.wait(ACTIVATION_WINDOW_MS);
    f.touch('hair');
    f.wait(TOUCH_MERGE_MS * 2);
    expect(send).not.toHaveBeenCalled();
  });

  it('對話不開放（非家對話等）：沒有開關', () => {
    useChatTouchPort.setState({ touchAllowed: false });
    const a = setup();
    expect(a.toggle()).toBeNull();
  });

  it('成品不是目前這段對話的：沒有開關', () => {
    expect(setup({ ...TARGET, sessionId: 's2' }).toggle()).toBeNull();
  });

  it('成品還沒綁到回覆節點：沒有開關', () => {
    expect(setup({ ...TARGET, nodeId: undefined }).toggle()).toBeNull();
  });

  it('對話變成不開放時開關關掉', () => {
    const f = setup();
    f.turnOn();
    act(() => { useChatTouchPort.setState({ touchAllowed: false }); });
    act(() => { useChatTouchPort.setState({ touchAllowed: true }); });
    expect(f.toggle()?.getAttribute('aria-checked')).toBe('false');
  });

  it('同一個框換了成品（內容或節點不同）：開關關掉', () => {
    const f = setup();
    f.turnOn();
    f.rerender({ ...TARGET, content: '<p>y</p>' });
    expect(f.toggle()?.getAttribute('aria-checked')).toBe('false');
    f.turnOn();
    f.rerender({ ...TARGET, content: '<p>y</p>', nodeId: 'a2' });
    expect(f.toggle()?.getAttribute('aria-checked')).toBe('false');
  });

  it('打開開關本身算上層的操作：打開後 5.5 秒內的點擊不算', () => {
    const f = setup();
    f.wait(ACTIVATION_WINDOW_MS); // 待機已滿
    fireEvent.click(f.toggle()!);
    f.touch('hair');
    f.wait(TOUCH_MERGE_MS);
    expect(send).not.toHaveBeenCalled();
    f.wait(ACTIVATION_WINDOW_MS);
    f.touch('hair');
    f.wait(TOUCH_MERGE_MS);
    expect(send).toHaveBeenCalledTimes(1);
  });
});

describe('收下與送出', () => {
  it('真人點擊：停手 1.5 秒後合成一則送出，綁定點擊時的對話；被拒的點擊不重設計時', () => {
    const f = setup();
    f.turnOn();
    f.touch('hair');
    f.wait(500);
    f.touch('hand');
    f.wait(1000);
    f.touch('lips'); // 名單外：不收，也不重設計時
    f.wait(TOUCH_MERGE_MS - 1000);
    expect(send).toHaveBeenCalledTimes(1);
    expect(send).toHaveBeenCalledWith('s1', 'chat.touch.sentence');
  });

  it('不像真人（沒有真人操作、焦點不在框或是框自己搶到的、分頁看不見）、上層自己剛有操作：都不收', () => {
    const f = setup();
    f.turnOn();
    const tryOnce = () => { f.touch('hair'); f.wait(TOUCH_MERGE_MS); };
    activation = false; tryOnce(); activation = true;
    focusedFrame = false; tryOnce(); focusedFrame = true;
    useChatTouchPort.setState({ focusEntry: null }); tryOnce(); // 框自己 focus()，之後的按鍵落進框裡
    useChatTouchPort.setState({ focusEntry: document.body }); tryOnce(); useChatTouchPort.setState({ focusEntry: f.frame() });
    vi.mocked(document.hasFocus).mockReturnValue(false); tryOnce(); vi.mocked(document.hasFocus).mockReturnValue(true);
    useChatTouchPort.setState({ parentInputAt: getSystemEpoch() }); tryOnce();
    expect(send).not.toHaveBeenCalled();
    useChatTouchPort.setState({ parentInputAt: getSystemEpoch() - ACTIVATION_WINDOW_MS });
    tryOnce();
    expect(send).toHaveBeenCalledTimes(1);
  });

  it('別的框、liveRun 不在時都不收', () => {
    const f = setup();
    f.turnOn();
    f.touch('hair', window);
    f.wait(TOUCH_MERGE_MS);
    expect(send).not.toHaveBeenCalled();
    act(() => { fireEvent.load(f.frame()!); fireEvent.load(f.frame()!); }); // load 沒跟上：liveRun 變 null
    f.touch('hair');
    f.wait(TOUCH_MERGE_MS);
    expect(send).not.toHaveBeenCalled();
  });

  it('在想時不收；離開待機時取消還沒送的那批；剛回完 5 秒內不收', () => {
    const f = setup();
    f.turnOn();
    f.touch('hair');
    act(() => { useChatSignal.setState({ state: 'thinking' }); });
    f.wait(TOUCH_MERGE_MS);
    f.touch('hair');
    f.wait(TOUCH_MERGE_MS);
    act(() => { useChatSignal.setState({ state: 'idle' }); });
    f.touch('hair');
    f.wait(TOUCH_MERGE_MS);
    expect(send).not.toHaveBeenCalled();
    f.wait(ACTIVATION_WINDOW_MS);
    f.touch('hair');
    f.wait(TOUCH_MERGE_MS);
    expect(send).toHaveBeenCalledTimes(1);
  });

  it('合併的 1.5 秒內框換了文件或卸載：那批不送；換文件時開關保留', () => {
    const f = setup();
    f.turnOn();
    f.touch('hair');
    f.rerender(TARGET, 'k2'); // 網頁成品切縮放：換文件、不卸載
    f.wait(TOUCH_MERGE_MS * 2);
    expect(send).not.toHaveBeenCalled();
    expect(f.toggle()?.getAttribute('aria-checked')).toBe('true');
    f.post({ channel: CHECK_CHANNEL, type: 'hello', run: 'r2' });
    f.touch('hair');
    f.unmount();
    f.wait(TOUCH_MERGE_MS * 2);
    expect(send).not.toHaveBeenCalled();
  });

  it('離開待機又很快回到待機：還沒送的那批照樣取消', () => {
    const f = setup();
    f.turnOn();
    f.touch('hair');
    act(() => { useChatSignal.setState({ state: 'thinking' }); });
    act(() => { useChatSignal.setState({ state: 'idle' }); });
    f.wait(TOUCH_MERGE_MS * 2);
    expect(send).not.toHaveBeenCalled();
  });

  it('送出後的冷卻期：那批最後一下的 5 秒內不收（一次真人操作最多換一則）；送不出也算', () => {
    send.mockReturnValueOnce(false);
    const f = setup();
    f.turnOn();
    f.touch('hair');
    f.wait(TOUCH_MERGE_MS);
    f.touch('cheek');
    f.wait(TOUCH_MERGE_MS);
    expect(send).toHaveBeenCalledTimes(1);
    f.wait(ACTIVATION_WINDOW_MS);
    f.touch('cheek');
    f.wait(TOUCH_MERGE_MS);
    expect(send).toHaveBeenCalledTimes(2);
  });

  it.each([
    ['送出進行中', () => useChatTouchPort.setState({ inFlight: 1 })],
    ['換了對話', () => useChatSignal.setState({ sessionId: 's2' })],
    ['這段對話有排著的插話', () => useInterjectionStore.setState({ bySession: { s1: [QUEUED] } })],
    ['開關被關掉', () => useChatTouchPort.setState({ touchAllowed: false })],
  ])('送出前再檢查：%s → 放棄，不重試', (_name, change) => {
    const f = setup();
    f.turnOn();
    f.touch('hair');
    act(() => { change(); vi.advanceTimersByTime(TOUCH_MERGE_MS); }); // 計時器在重畫前到點：驗的是送出前那一關
    f.wait(TOUCH_MERGE_MS * 2);
    expect(send).not.toHaveBeenCalled();
  });
});

describe('卡住時的提示（焦點不是真人點進框的）', () => {
  const stuckFocus = () => useChatTouchPort.setState({ focusEntry: null });
  const notice = () => screen.queryByText('artifacts.touch.refocus');

  it('只差焦點不是真人點進框的：不送、顯示提示；之後真人點進來，收下時（送出前）提示就消失', () => {
    const f = setup();
    f.turnOn();
    stuckFocus();
    f.touch('hair');
    f.wait(TOUCH_MERGE_MS);
    expect(send).not.toHaveBeenCalled();
    expect(notice()).toBeTruthy();
    useChatTouchPort.setState({ focusEntry: f.frame() });
    f.touch('hair');
    expect(notice()).toBeNull();
    expect(send).not.toHaveBeenCalled();
    f.wait(TOUCH_MERGE_MS);
    expect(send).toHaveBeenCalledTimes(1);
  });

  it.each([
    ['沒有真人操作（框自己亂叫）', () => { activation = false; }],
    ['焦點不在框', () => { focusedFrame = false; }],
    ['頁面沒焦點', () => { vi.mocked(document.hasFocus).mockReturnValue(false); }],
    ['分頁看不見', () => { visibility = 'hidden'; }],
    ['上層剛有操作', () => { useChatTouchPort.setState({ parentInputAt: getSystemEpoch() }); }],
  ])('焦點不乾淨，但%s：不顯示', (_name, change) => {
    const f = setup();
    f.turnOn();
    stuckFocus();
    change();
    f.touch('hair');
    f.wait(TOUCH_MERGE_MS);
    expect(notice()).toBeNull();
    expect(send).not.toHaveBeenCalled();
  });

  it('焦點不乾淨，但開關關著、剛打開開關、剛回完、冷卻期內：都不顯示（這幾關在前面）', () => {
    const f = setup();
    f.wait(ACTIVATION_WINDOW_MS);
    stuckFocus();
    f.touch('hair'); // 開關關著
    expect(notice()).toBeNull();
    fireEvent.click(f.toggle()!);
    f.touch('hair'); // 剛打開開關
    expect(notice()).toBeNull();
    f.wait(ACTIVATION_WINDOW_MS);
    act(() => { useChatSignal.setState({ state: 'thinking' }); });
    act(() => { useChatSignal.setState({ state: 'idle' }); });
    f.touch('hair'); // 剛回完
    expect(notice()).toBeNull();
    f.wait(ACTIVATION_WINDOW_MS);
    useChatTouchPort.setState({ focusEntry: f.frame() });
    f.touch('hair');
    f.wait(TOUCH_MERGE_MS);
    expect(send).toHaveBeenCalledTimes(1);
    stuckFocus();
    f.touch('hair'); // 冷卻期內
    expect(notice()).toBeNull();
    f.wait(ACTIVATION_WINDOW_MS);
    f.touch('hair'); // 對照：過了冷卻期才顯示
    expect(notice()).toBeTruthy();
    expect(send).toHaveBeenCalledTimes(1);
  });

  it('顯示後切換開關、換了成品：提示消失', () => {
    const f = setup();
    f.turnOn();
    stuckFocus();
    f.touch('hair');
    expect(notice()).toBeTruthy();
    fireEvent.click(f.toggle()!);
    expect(notice()).toBeNull();
    f.turnOn();
    f.touch('hair');
    expect(notice()).toBeTruthy();
    f.rerender({ ...TARGET, content: '<p>y</p>' });
    expect(notice()).toBeNull();
  });

  it('對話變成不開放、開關被關掉：提示消失（關著的開關下不留「剛才那下」）', () => {
    const f = setup();
    f.turnOn();
    stuckFocus();
    f.touch('hair');
    expect(notice()).toBeTruthy();
    act(() => { useChatTouchPort.setState({ touchAllowed: false }); });
    act(() => { useChatTouchPort.setState({ touchAllowed: true }); });
    expect(f.toggle()?.getAttribute('aria-checked')).toBe('false');
    expect(notice()).toBeNull();
  });
});

describe('上限與自動關', () => {
  it('每分鐘最多 MAX_TOUCH_PER_MINUTE 則：超過不送並提示', () => {
    useChatTouchPort.setState({ sentAt: Array.from({ length: MAX_TOUCH_PER_MINUTE }, () => getSystemEpoch()) });
    const f = setup();
    f.turnOn();
    f.touch('hair');
    f.wait(TOUCH_MERGE_MS);
    expect(send).not.toHaveBeenCalled();
    expect(screen.getByText('artifacts.touch.too_fast')).toBeTruthy();
  });

  it('連續 TOUCH_STREAK_LIMIT 則點擊之間沒打字：送出後開關關掉並說明', () => {
    useChatTouchPort.setState({ streak: TOUCH_STREAK_LIMIT - 1 });
    const f = setup();
    f.turnOn();
    f.touch('hair');
    f.wait(TOUCH_MERGE_MS);
    expect(send).toHaveBeenCalledTimes(1);
    expect(f.toggle()?.getAttribute('aria-checked')).toBe('false');
    expect(screen.getByText('artifacts.touch.streak_off')).toBeTruthy();
  });

  it('分頁切到背景：開關關掉並說明', () => {
    const f = setup();
    f.turnOn();
    visibility = 'hidden';
    act(() => { document.dispatchEvent(new Event('visibilitychange')); });
    expect(f.toggle()?.getAttribute('aria-checked')).toBe('false');
    expect(screen.getByText('artifacts.touch.hidden_off')).toBeTruthy();
  });
});
