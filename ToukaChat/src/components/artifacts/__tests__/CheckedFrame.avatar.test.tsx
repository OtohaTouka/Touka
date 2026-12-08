/**
 * ADR-0351 PR 4：形象框。「我在」之後送一次圖；檢視只收這個框、這個 nonce、`liveRun` 在時的，驗過、停手才存；
 * 存檔不重新掛載。jsdom 不會真的載入 srcdoc，這裡自己發框的訊息。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, render, screen } from '@testing-library/react';
import { CheckedFrame } from '../CheckedFrame';
import type { CheckTarget } from '@/hooks/useArtifactRenderReport';
import { CHECK_CHANNEL } from '@/lib/artifacts/renderCheck';
import { AVATAR_ASSETS_CHANNEL, AVATAR_VIEW_CHANNEL, avatarNodeId } from '@/lib/avatar/avatarFrame';
import { AVATAR_VIEW_SAVE_MS } from '@/lib/avatar/avatarView';

vi.mock('react-i18next', () => ({ useTranslation: () => ({ t: (k: string) => k }) }));

const TARGET: CheckTarget = { nodeId: avatarNodeId('v1', 1), kind: 'react', title: '形象', content: 'x', sessionId: 'home' };
let nonces: string[] = [];
const build = (nonce: string) => { nonces.push(nonce); return `<p>${nonce}</p>`; };
const images = { 'a.png': new Blob(['a'], { type: 'image/png' }) };

function setup(onView = vi.fn()) {
  const view = render(<CheckedFrame title="形象" target={TARGET} docKey="k1" build={build} avatar={{ images, onView }} />);
  const swap = (next: (v: unknown) => void) =>
    view.rerender(<CheckedFrame title="形象" target={TARGET} docKey="k1" build={build} avatar={{ images, onView: next }} />);
  const frame = () => screen.getByTitle('形象') as HTMLIFrameElement;
  const win = frame().contentWindow as Window;
  const posted = vi.spyOn(win, 'postMessage');
  const send = (data: Record<string, unknown>, source: Window | null = win) =>
    act(() => { window.dispatchEvent(new MessageEvent('message', { data: { nonce: nonces.at(-1), ...data }, source })); });
  const hello = (run: string) => send({ channel: CHECK_CHANNEL, type: 'hello', run });
  const saveView = (view: unknown, extra: Record<string, unknown> = {}, source?: Window | null) =>
    send({ channel: AVATAR_VIEW_CHANNEL, type: 'view', view, ...extra }, source);
  const assetsSent = () => posted.mock.calls.filter(([message]) => (message as { channel?: string }).channel === AVATAR_ASSETS_CHANNEL);
  return { ...view, frame, posted, hello, saveView, assetsSent, onView, swap };
}

beforeEach(() => { nonces = []; vi.useFakeTimers(); });
afterEach(() => vi.useRealTimers());

describe('形象框', () => {
  it('「我在」之後才送圖，每次執行只送一次；成品自己重新執行時再送', () => {
    const { hello, assetsSent } = setup();
    expect(assetsSent()).toHaveLength(0);
    hello('r1');
    hello('r1');
    expect(assetsSent()).toHaveLength(1);
    expect(assetsSent()[0]).toEqual([{ channel: AVATAR_ASSETS_CHANNEL, nonce: nonces.at(-1), type: 'assets', assets: images }, '*']);
    hello('r2');
    expect(assetsSent()).toHaveLength(2);
  });

  it('檢視停手一秒才存，只存最後一次；不合格的、別的 nonce、別的來源、「我在」之前的不收', () => {
    const { hello, saveView, onView } = setup();
    saveView({ scale: 1, x: 0, y: 0 }); // 還沒說「我在」
    hello('r1');
    saveView({ scale: 99, x: 0, y: 0 });
    saveView({ scale: 2, x: 0, y: 0 }, { nonce: 'other' });
    saveView({ scale: 2, x: 0, y: 0 }, {}, null);
    act(() => { vi.advanceTimersByTime(AVATAR_VIEW_SAVE_MS * 2); });
    expect(onView).not.toHaveBeenCalled();
    saveView({ scale: 1.2, x: 1, y: 1 });
    act(() => { vi.advanceTimersByTime(AVATAR_VIEW_SAVE_MS / 2); });
    saveView({ scale: 1.5, x: 2, y: 3 });
    act(() => { vi.advanceTimersByTime(AVATAR_VIEW_SAVE_MS - 1); });
    expect(onView).not.toHaveBeenCalled();
    act(() => { vi.advanceTimersByTime(1); });
    expect(onView.mock.calls).toEqual([[{ scale: 1.5, x: 2, y: 3 }]]);
  });

  it('存檢視不換框的內容（不重新掛載）；卸載前還沒存的照存', () => {
    const { hello, saveView, onView, frame, unmount } = setup();
    hello('r1');
    const before = frame().srcdoc;
    saveView({ scale: 3, x: 0, y: 0 });
    act(() => { vi.advanceTimersByTime(AVATAR_VIEW_SAVE_MS); });
    expect(frame().srcdoc).toBe(before);
    expect(nonces).toHaveLength(1);
    saveView({ scale: 4, x: 0, y: 0 });
    unmount();
    expect(onView.mock.calls.at(-1)).toEqual([{ scale: 4, x: 0, y: 0 }]);
  });

  it('收到檢視時就定好存到哪裡：停手期間換了存檔函式（換靈魂、換帳號），仍存到收到時的；之後收到的才用新的', () => {
    const { hello, saveView, onView, swap } = setup();
    hello('r1');
    saveView({ scale: 2, x: 0, y: 0 });
    const next = vi.fn();
    swap(next);
    act(() => { vi.advanceTimersByTime(AVATAR_VIEW_SAVE_MS); });
    expect(onView.mock.calls).toEqual([[{ scale: 2, x: 0, y: 0 }]]);
    expect(next).not.toHaveBeenCalled();
    saveView({ scale: 3, x: 0, y: 0 });
    act(() => { vi.advanceTimersByTime(AVATAR_VIEW_SAVE_MS); });
    expect(next.mock.calls).toEqual([[{ scale: 3, x: 0, y: 0 }]]);
  });

  it('一般成品不送圖、不收檢視', () => {
    const onView = vi.fn();
    render(<CheckedFrame title="一般" target={{ ...TARGET, nodeId: 'a1' }} docKey="k1" build={build} />);
    const win = (screen.getByTitle('一般') as HTMLIFrameElement).contentWindow as Window;
    const posted = vi.spyOn(win, 'postMessage');
    act(() => { window.dispatchEvent(new MessageEvent('message', { data: { channel: CHECK_CHANNEL, nonce: nonces.at(-1), type: 'hello', run: 'r1' }, source: win })); });
    act(() => { window.dispatchEvent(new MessageEvent('message', { data: { channel: AVATAR_VIEW_CHANNEL, nonce: nonces.at(-1), type: 'view', view: { scale: 1, x: 0, y: 0 } }, source: win })); });
    act(() => { vi.advanceTimersByTime(AVATAR_VIEW_SAVE_MS); });
    expect(posted.mock.calls.some(([m]) => (m as { channel?: string }).channel === AVATAR_ASSETS_CHANNEL)).toBe(false);
    expect(onView).not.toHaveBeenCalled();
  });
});
