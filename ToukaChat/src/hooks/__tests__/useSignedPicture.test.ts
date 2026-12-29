/**
 * 用登入身分抓圖（ADR-0386）：同時最多 3 張、同一張只抓一次、沒人要就中止、429 再試、只收五種圖而且一律是
 * `data:` 網址、換帳號與登出清掉重抓、帶 since 確認、明確被拒換成原因、連線失敗留著舊圖、記憶體上限、
 * 工作結束時不在畫面上的圖回來時確認一次、上次沒畫完的向量圖先不畫。fetchTouka 換成假的後端。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, renderHook, waitFor } from '@testing-library/react';

const net = vi.hoisted(() => ({
  fetchTouka: vi.fn(),
  listeners: [] as (() => void)[],
  scope: null as null | { proxyOrigin: string; authenticatedPrincipalId: string; authEpoch: number },
}));
const browser = vi.hoisted(() => {
  const state = { paint: (_entries: { identifier: string }[]) => {} };
  class FakeObserver {
    static supportedEntryTypes = ['element'];
    constructor(private readonly tell: (list: { getEntries: () => unknown[] }) => void) {}
    observe({ type }: { type: string }) { if (type === 'element') state.paint = (entries) => this.tell({ getEntries: () => entries }); }
  }
  vi.stubGlobal('PerformanceObserver', FakeObserver);
  return state;
});
vi.mock('@/lib/connections', () => ({
  captureRequestScope: () => net.scope,
  isRequestScopeCurrent: (scope: unknown) => scope === net.scope,
  subscribeCredentialScope: (fn: () => void) => { net.listeners.push(fn); return () => {}; },
  fetchTouka: net.fetchTouka,
}));

import { MAX_PICTURE_FETCHES, MAX_PICTURE_MEMORY, useSignedPicture } from '../useSignedPicture';
import { BUSY_RETRY_MS, MAX_BUSY_RETRIES } from '../useAvatarSync';
import { signalWorkEnded } from '../useWorkEnded';

const VERSION = 'X-Touka-Image-Version';
const WRITTEN = 'Tue, 01 Dec 2026 00:00:00 GMT';
const signIn = (who: string) => {
  net.scope = { proxyOrigin: 'http://synthetic', authenticatedPrincipalId: who, authEpoch: 1 };
  net.listeners.forEach((fn) => fn());
};
const signOut = () => { net.scope = null; net.listeners.forEach((fn) => fn()); };

const picture = (body: BodyInit, version = 'v1', type = 'image/png') =>
  new Response(body, { headers: { 'Content-Type': type, [VERSION]: version, 'Last-Modified': WRITTEN } });
const refused = (status: number, code: string, reason?: string) => new Response(
  JSON.stringify({ detail: { code, ...(reason ? { reason } : {}) } }), { status, headers: { 'Content-Type': 'application/json' } });
const dataUrl = (text: string, type = 'image/png') => `data:${type};base64,${btoa(text)}`;

type Answer = (url: URL, init: { signal: AbortSignal }) => Response | Promise<Response>;
let answer: Answer;
const asked = () => net.fetchTouka.mock.calls.map(([, path]) => path as string);
const sinceOf = (path: string) => new URL(path, 'http://synthetic').searchParams.get('since');

const show = (apiPath: string, options: { enabled?: boolean; recheck?: boolean } = {}) =>
  renderHook(() => useSignedPicture(apiPath, { enabled: true, ...options }));

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((r) => { resolve = r; });
  return { promise, resolve };
}
/** 瀏覽器解出來的圖。 */
const drawn = (width: number, height: number) => Object.defineProperties(
  document.createElement('img'), { naturalWidth: { value: width }, naturalHeight: { value: height } }) as HTMLImageElement;
/** 瀏覽器說這張畫到螢幕上了（Element Timing）。 */
const painted = (identifier: string) => act(() => browser.paint([{ identifier }]));
/** 瀏覽器裡還留著記號的圖。 */
const marks = () => Array.from({ length: window.localStorage.length }, (_, i) => window.localStorage.key(i) as string)
  .filter((key) => key.startsWith('touka_picture_drawing:')).map((key) => key.split('path=')[1]).sort();
const settle = () => act(async () => { await new Promise((r) => { setTimeout(r, 20); }); });

beforeEach(() => {
  window.localStorage.clear();
  answer = () => picture('one');
  net.fetchTouka.mockReset().mockImplementation(async (_origin: string, path: string, init: { signal: AbortSignal }) =>
    answer(new URL(path, 'http://synthetic'), init));
  signIn('u1'); // 換了一次身分：上一個測試的快取清掉
});
afterEach(() => { vi.useRealTimers(); vi.restoreAllMocks(); });

describe('useSignedPicture', () => {
  it('帶登入抓、不進瀏覽器快取，變成 data: 網址與檔案時間', async () => {
    const { result } = show('/v1/p?path=a.png');
    expect(result.current.picture).toBeUndefined();
    await waitFor(() => expect(result.current.picture?.url).toBe(dataUrl('one')));
    expect(result.current.picture?.modifiedAt).toBe(Date.parse(WRITTEN));
    expect(net.fetchTouka).toHaveBeenCalledWith('http://synthetic', '/v1/p?path=a.png', expect.objectContaining({
      cache: 'no-store', nonStreaming: true, requestScope: net.scope, signal: expect.any(AbortSignal),
    }));
  });

  it('還沒要抓就不送；手上已經有的直接拿來用', async () => {
    const waiting = show('/v1/p?path=a.png', { enabled: false });
    await settle();
    expect(asked()).toEqual([]);
    show('/v1/p?path=a.png');
    await waitFor(() => expect(waiting.result.current.picture?.url).toBe(dataUrl('one')));
    expect(asked()).toHaveLength(1);
  });

  it(`同時最多 ${MAX_PICTURE_FETCHES} 張，同一張大家共用一次`, async () => {
    expect(MAX_PICTURE_FETCHES).toBe(3); // 後端每人 4 張（routers/project_files.py 的 MAX_PICTURE_READS），留一張給別的分頁
    let running = 0;
    let peak = 0;
    answer = async () => {
      running += 1;
      peak = Math.max(peak, running);
      await new Promise((r) => { setTimeout(r, 5); });
      running -= 1;
      return picture('one');
    };
    const views = Array.from({ length: 8 }, (_, i) => show(`/v1/p?path=${i % 7}.png`)); // 0 號有兩個人要
    await waitFor(() => expect(views.every((view) => view.result.current.picture?.url)).toBe(true));
    expect(peak).toBe(3);
    expect(asked()).toHaveLength(7);
  });

  it('沒人要了就中止、排隊的不送；馬上又有人要的不重抓', async () => {
    const signals: AbortSignal[] = [];
    const held = deferred<void>();
    answer = (_url, init) => { signals.push(init.signal); return held.promise.then(() => picture('late')); };
    const views = Array.from({ length: 4 }, (_, i) => show(`/v1/p?path=${i}.png`));
    await waitFor(() => expect(signals).toHaveLength(3));
    views[3].unmount(); // 還在排隊
    views[0].unmount();
    await waitFor(() => expect(signals[0].aborted).toBe(true));
    views[1].unmount(); // 排版變了重掛：同一刻卸載又掛上
    const again = show('/v1/p?path=1.png');
    await settle();
    expect(signals[1].aborted).toBe(false);
    held.resolve();
    await waitFor(() => expect(again.result.current.picture?.url).toBe(dataUrl('late')));
    expect(asked()).toHaveLength(3);
    expect(show('/v1/p?path=0.png', { enabled: false }).result.current.picture).toBeUndefined();
  });

  it(`429 等一下再試，最多再試 ${MAX_BUSY_RETRIES} 次`, async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
    let busy = 1;
    answer = () => (busy-- > 0 ? refused(429, 'PROJECT_IMAGE_BUSY') : picture('one'));
    const first = show('/v1/p?path=a.png');
    await act(() => vi.advanceTimersByTimeAsync(BUSY_RETRY_MS));
    vi.useRealTimers();
    await waitFor(() => expect(first.result.current.picture?.url).toBe(dataUrl('one')));

    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
    net.fetchTouka.mockClear();
    answer = () => refused(429, 'PROJECT_IMAGE_BUSY');
    const second = show('/v1/p?path=b.png');
    await act(() => vi.advanceTimersByTimeAsync(BUSY_RETRY_MS * 10));
    vi.useRealTimers();
    await waitFor(() => expect(second.result.current.picture?.problem).toBe('unavailable'));
    expect(asked()).toHaveLength(1 + MAX_BUSY_RETRIES);
  });

  it.each(['image/png', 'image/jpeg', 'image/webp', 'image/gif', 'image/svg+xml'])('收 %s，只給 data: 網址', async (type) => {
    answer = () => picture('<svg/>', 'v1', type);
    const { result } = show('/v1/p?path=a');
    await waitFor(() => expect(result.current.picture?.url).toBe(dataUrl('<svg/>', type)));
  });

  it.each(['text/html', 'application/octet-stream', 'image/svg+xml-evil', ''])('不收 %j', async (type) => {
    answer = () => new Response(new Blob(['<script>'], { type }));
    const { result } = show('/v1/p?path=a');
    await waitFor(() => expect(result.current.picture?.problem).toBe('unavailable'));
    expect(result.current.picture?.url).toBeUndefined();
  });

  it.each([
    [refused(422, 'VALIDATION_ERROR', 'missing'), 'missing'],
    [refused(422, 'VALIDATION_ERROR', 'too_large'), 'too_large'],
    [refused(422, 'VALIDATION_ERROR', 'not_image'), 'not_image'],
    [refused(422, 'VALIDATION_ERROR', 'not_allowed'), 'not_allowed'],
    [new Response(JSON.stringify({ detail: [{ type: 'string_too_long' }] }), { status: 422 }), 'not_allowed'],
    [refused(403, 'AUTH_PERMISSION_DENIED'), 'forbidden'],
    [refused(409, 'PROJECT_ON_COMPUTER'), 'on_computer'],
    [refused(404, 'SYSTEM_NOT_FOUND'), 'unavailable'],
    [refused(500, 'SYSTEM_ERROR'), 'unavailable'],
  ])('拿不到時說得出是哪一種（%#）', async (response, problem) => {
    answer = () => response.clone();
    const { result } = show('/v1/p?path=a');
    await waitFor(() => expect(result.current.picture?.problem).toBe(problem));
  });

  it('登出清掉、沒登入不送；換成另一個帳號後，還在畫面上的用新身分重抓', async () => {
    const { result } = show('/v1/p?path=a.png');
    await waitFor(() => expect(result.current.picture?.url).toBe(dataUrl('one')));
    act(signOut);
    expect(result.current.picture).toBeUndefined();
    await settle();
    expect(asked()).toHaveLength(1);
    answer = () => picture('two');
    act(() => signIn('u2'));
    await waitFor(() => expect(result.current.picture?.url).toBe(dataUrl('two')));
    expect(sinceOf(asked()[1])).toBeNull();
  });

  it('路上換了帳號：舊的回答不寫回', async () => {
    const held = deferred<Response>();
    answer = () => held.promise;
    const { result, unmount } = show('/v1/p?path=a.png');
    await waitFor(() => expect(asked()).toHaveLength(1));
    answer = () => refused(403, 'AUTH_PERMISSION_DENIED');
    act(() => signIn('u2'));
    await waitFor(() => expect(result.current.picture?.problem).toBe('forbidden'));
    held.resolve(picture('from u1'));
    await settle();
    expect(result.current.picture?.url).toBeUndefined();
    unmount();
  });

  it('工作結束帶 since 確認：沒變不換圖，變了換成新的，新的到之前舊的還在', async () => {
    const { result } = show('/v1/p?path=a.png');
    await waitFor(() => expect(result.current.picture?.url).toBe(dataUrl('one')));
    answer = () => new Response(null, { status: 204 });
    act(() => signalWorkEnded());
    await waitFor(() => expect(asked()).toHaveLength(2));
    await settle();
    expect(sinceOf(asked()[1])).toBe('v1');
    expect(result.current.picture?.url).toBe(dataUrl('one'));

    const held = deferred<Response>();
    answer = () => held.promise;
    act(() => signalWorkEnded());
    await waitFor(() => expect(asked()).toHaveLength(3));
    expect(result.current.picture?.url).toBe(dataUrl('one'));
    held.resolve(picture('two', 'v2'));
    await waitFor(() => expect(result.current.picture?.url).toBe(dataUrl('two')));
    answer = () => new Response(null, { status: 204 });
    act(() => signalWorkEnded());
    await waitFor(() => expect(asked()).toHaveLength(4));
    expect(sinceOf(asked()[3])).toBe('v2');
  });

  it.each([
    [refused(403, 'AUTH_PERMISSION_DENIED'), 'forbidden'],
    [refused(422, 'VALIDATION_ERROR', 'missing'), 'missing'],
  ])('確認時明確被拒：圖換成原因，手上的也不留（%#）', async (response, problem) => {
    const { result } = show('/v1/p?path=a.png');
    await waitFor(() => expect(result.current.picture?.url).toBeDefined());
    answer = () => response.clone();
    act(() => signalWorkEnded());
    await waitFor(() => expect(result.current.picture?.problem).toBe(problem));
    expect(result.current.picture?.url).toBeUndefined();
    answer = () => picture('back');
    act(() => signalWorkEnded());
    await waitFor(() => expect(result.current.picture?.url).toBe(dataUrl('back')));
    expect(sinceOf(asked().at(-1) as string)).toBeNull();
  });

  it('換過的圖到了：還沒解出來之前先用舊的長寬，畫面不跳', async () => {
    const { result } = show('/v1/p?path=a.png');
    await waitFor(() => expect(result.current.picture?.url).toBe(dataUrl('one')));
    act(() => result.current.loaded(drawn(640, 480)));
    answer = () => picture('two', 'v2');
    act(() => signalWorkEnded());
    await waitFor(() => expect(result.current.picture?.url).toBe(dataUrl('two')));
    expect(result.current.picture?.size).toEqual({ width: 640, height: 480 });
  });

  it('確認時連不上或後端出錯：已經顯示的留著，下次工作結束再確認', async () => {
    const { result } = show('/v1/p?path=a.png');
    await waitFor(() => expect(result.current.picture?.url).toBeDefined());
    answer = () => refused(500, 'SYSTEM_ERROR');
    act(() => signalWorkEnded());
    await waitFor(() => expect(asked()).toHaveLength(2));
    await settle();
    answer = () => { throw new TypeError('offline'); };
    act(() => signalWorkEnded());
    await waitFor(() => expect(asked()).toHaveLength(3));
    await settle();
    expect(result.current.picture).toMatchObject({ url: dataUrl('one') });
    expect(result.current.picture?.problem).toBeUndefined();
  });

  it('捲走再捲回來不重抓；離開的時候有工作結束過，回來才帶 since 確認一次', async () => {
    const first = show('/v1/p?path=a.png');
    await waitFor(() => expect(first.result.current.picture?.url).toBeDefined());
    first.unmount();
    await settle();
    const second = show('/v1/p?path=a.png');
    expect(second.result.current.picture?.url).toBe(dataUrl('one')); // 第一次畫面就是圖
    await settle();
    expect(asked()).toHaveLength(1);
    second.unmount();
    signalWorkEnded();
    answer = () => picture('two', 'v2');
    const third = show('/v1/p?path=a.png');
    expect(third.result.current.picture?.url).toBe(dataUrl('one'));
    await waitFor(() => expect(third.result.current.picture?.url).toBe(dataUrl('two')));
    expect(asked()).toHaveLength(2);
    expect(sinceOf(asked()[1])).toBe('v1');
  });

  it('抓的時候又有工作結束：抓完再確認一次', async () => {
    const held = deferred<Response>();
    answer = () => held.promise;
    const { result } = show('/v1/p?path=a.png');
    await waitFor(() => expect(asked()).toHaveLength(1));
    act(() => signalWorkEnded());
    answer = () => picture('two', 'v2');
    held.resolve(picture('one'));
    await waitFor(() => expect(result.current.picture?.url).toBe(dataUrl('two')));
    expect(asked()).toHaveLength(2);
  });

  it('放大畫面打開時確認一次，只有一次；按再試一次也會送', async () => {
    const small = show('/v1/p?path=a.png');
    await waitFor(() => expect(small.result.current.picture?.url).toBeDefined());
    answer = () => new Response(null, { status: 204 });
    const large = show('/v1/p?path=a.png', { recheck: true });
    await waitFor(() => expect(asked()).toHaveLength(2));
    expect(sinceOf(asked()[1])).toBe('v1');
    await settle();
    expect(asked()).toHaveLength(2);
    act(() => large.result.current.retry());
    await waitFor(() => expect(asked()).toHaveLength(3));
  });

  it('打不開的圖記成壞掉，檔案沒換過就不再拿出來試；長寬記下來，回來時就有', async () => {
    const first = show('/v1/p?path=a.png');
    await waitFor(() => expect(first.result.current.picture?.url).toBeDefined());
    act(() => first.result.current.loaded(drawn(640, 480)));
    first.unmount();
    const second = show('/v1/p?path=a.png');
    expect(second.result.current.picture?.size).toEqual({ width: 640, height: 480 });
    act(() => second.result.current.broken());
    answer = () => new Response(null, { status: 204 });
    act(() => signalWorkEnded());
    await waitFor(() => expect(sinceOf(asked().at(-1) as string)).toBe('v1'));
    await settle();
    expect(second.result.current.picture).toMatchObject({ problem: 'broken' });
    expect(second.result.current.picture?.url).toBeUndefined();
    answer = () => picture('fixed', 'v2');
    act(() => second.result.current.retry());
    await waitFor(() => expect(second.result.current.picture?.url).toBe(dataUrl('fixed')));
    expect(sinceOf(asked().at(-1) as string)).toBeNull(); // 按再試一次是整張重拿
  });

  /** 畫到一半整個分頁停住、只能關掉：留在瀏覽器裡的東西就是那一刻的樣子。 */
  async function stopHalfway(view: ReturnType<typeof show>) {
    const left = Array.from({ length: window.localStorage.length }, (_, i) => window.localStorage.key(i) as string)
      .map((key) => [key, window.localStorage.getItem(key) as string]);
    view.unmount();
    await settle();
    left.forEach(([key, value]) => window.localStorage.setItem(key, value));
    act(() => signIn('u1')); // 重新打開網頁：手上的圖都沒有了
  }

  it('上次沒畫完的向量圖：先不畫，按了才畫；畫得出來以後就照常', async () => {
    answer = () => picture('<svg/>', 'v1', 'image/svg+xml');
    const first = show('/v1/p?path=heavy.svg');
    await waitFor(() => expect(first.result.current.picture?.url).toBeDefined());
    await stopHalfway(first);

    let second = show('/v1/p?path=heavy.svg');
    const other = show('/v1/p?path=other.svg'); // 別張不受影響
    await waitFor(() => expect(second.result.current.picture?.problem).toBe('stalled'));
    await waitFor(() => expect(other.result.current.picture?.url).toBeDefined());
    expect(second.result.current.picture?.url).toBeUndefined();
    act(() => signalWorkEnded()); // 不會自己又試一次
    await settle();
    expect(second.result.current.picture?.problem).toBe('stalled');
    second.unmount(); // 捲走了再重新整理：記號還要在
    await settle();
    act(() => signIn('u1'));
    second = show('/v1/p?path=heavy.svg');
    await waitFor(() => expect(second.result.current.picture?.problem).toBe('stalled'));
    act(() => second.result.current.retry());
    await waitFor(() => expect(second.result.current.picture?.url).toBe(dataUrl('<svg/>', 'image/svg+xml')));
    await stopHalfway(second); // 又停住：下次還是先不畫

    const third = show('/v1/p?path=heavy.svg');
    await waitFor(() => expect(third.result.current.picture?.problem).toBe('stalled'));
    act(() => third.result.current.retry());
    await waitFor(() => expect(third.result.current.picture?.url).toBeDefined());
    act(() => third.result.current.loaded(drawn(150, 150)));
    painted('/v1/p?path=heavy.svg');
    await stopHalfway(third);
    const fourth = show('/v1/p?path=heavy.svg');
    await waitFor(() => expect(fourth.result.current.picture?.url).toBeDefined());
  });

  it.each([
    ['打不開的', (view: ReturnType<typeof show>) => act(() => view.result.current.broken())],
    ['畫完之前就捲走的', (view: ReturnType<typeof show>) => view.unmount()],
  ])('%s向量圖不算停住：下次照常畫', async (_name, finish) => {
    answer = () => picture('<svg/>', 'v1', 'image/svg+xml');
    const first = show('/v1/p?path=b.svg');
    await waitFor(() => expect(first.result.current.picture?.url).toBeDefined());
    finish(first);
    await settle();
    await stopHalfway(first);
    const second = show('/v1/p?path=b.svg');
    await waitFor(() => expect(second.result.current.picture?.url).toBeDefined());
  });

  it('載入好了還不算畫好：瀏覽器說畫到螢幕上了才拿掉記號，而且只拿自己這張', async () => {
    answer = () => picture('<svg/>', 'v1', 'image/svg+xml');
    const first = show('/v1/p?path=late.svg');
    await waitFor(() => expect(first.result.current.picture?.url).toBeDefined());
    expect(first.result.current.paintMark).toEqual({ elementtiming: '/v1/p?path=late.svg' });
    window.localStorage.setItem('touka_picture_drawing:/v1/p?path=elsewhere.svg', 'true'); // 別的分頁正在畫的
    act(() => first.result.current.loaded(drawn(150, 150)));
    await settle();
    expect(marks()).toEqual(['elsewhere.svg', 'late.svg']);
    painted('/v1/p?path=elsewhere.svg');
    painted('/v1/p?path=late.svg');
    expect(marks()).toEqual(['elsewhere.svg']);
  });

  it.each([
    ['切到別的分頁', () => { vi.spyOn(document, 'hidden', 'get').mockReturnValue(true); document.dispatchEvent(new Event('visibilitychange')); }],
    ['重新整理或關掉', () => { window.dispatchEvent(new Event('pagehide')); }],
  ])('還能處理「%s」的網頁不是停住：沒收到畫好的通知也拿掉記號', async (_name, leave) => {
    answer = () => picture('<svg/>', 'v1', 'image/svg+xml');
    const first = show('/v1/p?path=leave.svg');
    await waitFor(() => expect(first.result.current.picture?.url).toBeDefined());
    document.dispatchEvent(new Event('visibilitychange')); // 切回來，不是離開
    expect(marks()).toEqual(['leave.svg']);
    leave();
    expect(marks()).toEqual([]);
  });

  it('不會說畫好了的瀏覽器：圖還看得到時換了新版本，照常顯示，不說上次沒畫完', async () => {
    answer = () => picture('<svg/>', 'v1', 'image/svg+xml');
    const { result } = show('/v1/p?path=quiet.svg');
    await waitFor(() => expect(result.current.picture?.url).toBeDefined());
    act(() => result.current.loaded(drawn(150, 150)));
    const before = result.current.picture?.url;
    answer = () => picture('<svg id="2"/>', 'v2', 'image/svg+xml');
    act(() => signalWorkEnded());
    await waitFor(() => expect(result.current.picture?.url).not.toBe(before));
    expect(result.current.picture?.problem).toBeUndefined();
    expect(marks()).toEqual(['quiet.svg']); // 還不知道，記號留著
  });

  it('分頁在背景不會畫：載入好就拿掉記號，別的分頁才不會誤以為停住', async () => {
    answer = () => picture('<svg/>', 'v1', 'image/svg+xml');
    const first = show('/v1/p?path=back.svg');
    await waitFor(() => expect(first.result.current.picture?.url).toBeDefined());
    vi.spyOn(document, 'hidden', 'get').mockReturnValue(true);
    act(() => first.result.current.loaded(drawn(150, 150)));
    expect(marks()).toEqual([]);
  });

  it('畫好以後問過、沒有換過的向量圖：畫面上不會再畫，也就不再記', async () => {
    answer = () => picture('<svg/>', 'v1', 'image/svg+xml');
    const first = show('/v1/p?path=c.svg');
    await waitFor(() => expect(first.result.current.picture?.url).toBeDefined());
    act(() => first.result.current.loaded(drawn(150, 150)));
    painted('/v1/p?path=c.svg');
    answer = () => new Response(null, { status: 204 });
    act(() => signalWorkEnded());
    await waitFor(() => expect(asked()).toHaveLength(2));
    await settle();
    await stopHalfway(first);
    answer = () => picture('<svg/>', 'v1', 'image/svg+xml');
    const second = show('/v1/p?path=c.svg');
    await waitFor(() => expect(second.result.current.picture?.url).toBeDefined());
  });

  it('點陣圖不記：再大也只是解碼，不會停住分頁', async () => {
    const first = show('/v1/p?path=a.png');
    await waitFor(() => expect(first.result.current.picture?.url).toBeDefined());
    await stopHalfway(first);
    const second = show('/v1/p?path=a.png');
    await waitFor(() => expect(second.result.current.picture?.url).toBeDefined());
  });

  it('記憶體有上限：最久沒用的先丟，還在畫面上的不丟', async () => {
    expect(MAX_PICTURE_MEMORY).toBe(64 * 1024 * 1024);
    const big = 'x'.repeat(18 * 1024 * 1024); // 變成文字約 24 MB，第三張就超過
    answer = () => picture(big);
    const kept = show('/v1/p?path=kept.png');
    await waitFor(() => expect(kept.result.current.picture?.url).toBeDefined(), { timeout: 10_000 });
    for (const name of ['old', 'new']) {
      const { result, unmount } = show(`/v1/p?path=${name}.png`);
      await waitFor(() => expect(result.current.picture?.url).toBeDefined(), { timeout: 10_000 });
      unmount();
      await settle();
    }
    expect(kept.result.current.picture?.url).toBeDefined();
    expect(asked().filter((path) => path.includes('kept.png'))).toHaveLength(1); // 一直都在，不是丟掉又重抓
    expect(show('/v1/p?path=old.png', { enabled: false }).result.current.picture).toBeUndefined();
    expect(show('/v1/p?path=new.png', { enabled: false }).result.current.picture?.url).toBeDefined();
  }, 30_000);
});
