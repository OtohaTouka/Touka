/**
 * 回覆裡的專案圖片（ADR-0386）：每一種拿不到的樣子都說得清楚、「之後改過」、串流時不重抓也不換節點、
 * 進到畫面才抓、段落裡沒有 div、在連結裡點圖是放大。圖從假的後端來，抓圖的 hook 是真的。
 */
import React from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { SafeMarkdown } from '../SafeMarkdown';
import { ProjectPictures } from '@/lib/projectPictures';
import { signalWorkEnded } from '@/hooks/useWorkEnded';

const net = vi.hoisted(() => ({ fetchTouka: vi.fn(), listeners: [] as (() => void)[], scope: {} as object }));
vi.mock('@/lib/connections', () => ({
  getActiveProxyUrl: () => 'http://localhost:8000',
  captureRequestScope: () => net.scope,
  isRequestScopeCurrent: (scope: unknown) => scope === net.scope,
  subscribeCredentialScope: (fn: () => void) => { net.listeners.push(fn); return () => {}; },
  fetchTouka: net.fetchTouka,
}));

const WRITTEN = 'Tue, 01 Dec 2026 00:00:00 GMT';
const FILE_TIME = Date.parse(WRITTEN);
const ONE = `data:image/png;base64,${btoa('one')}`;
const picture = (body = 'one', version = 'v1') =>
  new Response(body, { headers: { 'Content-Type': 'image/png', 'X-Touka-Image-Version': version, 'Last-Modified': WRITTEN } });
const refused = (status: number, code: string, reason?: string) => new Response(
  JSON.stringify({ detail: { code, reason } }), { status, headers: { 'Content-Type': 'application/json' } });
let answer: () => Response;
const asked = () => net.fetchTouka.mock.calls.map(([, path]) => path as string);

const openPicture = vi.fn();
const project = { projectId: 'p 1', onComputer: false, openPicture };
type Props = { text: string; writtenAt?: number; pictures?: typeof project | null };
function Reply({ text, writtenAt, pictures = project }: Props) {
  return <ProjectPictures.Provider value={pictures}><SafeMarkdown writtenAt={writtenAt}>{text}</SafeMarkdown></ProjectPictures.Provider>;
}
const shown = async () => {
  const img = await screen.findByRole<HTMLImageElement>('img');
  await waitFor(() => expect(img.src).toBe(ONE));
  return img;
};

beforeEach(() => {
  answer = () => picture();
  net.fetchTouka.mockReset().mockImplementation(async () => answer());
  openPicture.mockReset();
  net.scope = {};
  net.listeners.forEach((fn) => fn()); // 上一個測試的快取清掉
});
afterEach(() => vi.unstubAllGlobals());

describe('回覆裡的專案圖片', () => {
  it('抓這段對話的專案裡那張圖；點了開放大畫面', async () => {
    const { container } = render(<Reply text="看這張 ![第三輪](renders/第%203%20輪.png) 好了" />);
    const img = await shown();
    expect(img).toHaveAttribute('alt', '第三輪');
    const url = new URL(asked()[0], 'http://synthetic');
    expect(url.pathname).toBe('/v1/ui/projects/p%201/image');
    expect(url.searchParams.get('path')).toBe('renders/第 3 輪.png');
    fireEvent.click(screen.getByRole('button', { name: '第三輪' }));
    expect(openPicture).toHaveBeenCalledWith('renders/第 3 輪.png');
    expect(container.querySelector('p div')).toBeNull(); // 段落是真的 <p>，裡面不能有 div
  });

  it('沒寫說明就用檔名', async () => {
    render(<Reply text="![](renders/a.png)" />);
    expect(await shown()).toHaveAttribute('alt', 'a.png');
  });

  it.each([
    [refused(422, 'VALIDATION_ERROR', 'missing'), '找不到這張圖（可能改名或刪掉了）'],
    [refused(422, 'VALIDATION_ERROR', 'too_large'), '這張圖超過 20 MB，這裡不顯示'],
    [refused(422, 'VALIDATION_ERROR', 'not_image'), '這個檔不是看得懂的圖片'],
    [refused(422, 'VALIDATION_ERROR', 'not_allowed'), '這個檔不能在這裡看'],
    [refused(403, 'AUTH_PERMISSION_DENIED'), '你現在看不到這個專案的檔案'],
    [refused(409, 'PROJECT_ON_COMPUTER'), '這張圖在你的電腦上，請直接開資料夾看'],
    [refused(500, 'SYSTEM_ERROR'), '現在讀不到這張圖'],
  ])('拿不到時寫原因與路徑，不是破圖（%#）', async (response, words) => {
    answer = () => response.clone();
    const { container } = render(<Reply text="![圖](renders/a.png)" />);
    expect(await screen.findByText(words)).toBeInTheDocument();
    expect(screen.getByText('renders/a.png')).toBeInTheDocument();
    expect(container.querySelector('img')).toBeNull();
    expect(container.querySelector('p div')).toBeNull();
  });

  it('按再試一次會重抓', async () => {
    answer = () => refused(500, 'SYSTEM_ERROR');
    render(<Reply text="![圖](renders/a.png)" />);
    const again = await screen.findByRole('button', { name: '再試一次' });
    answer = () => picture();
    fireEvent.click(again);
    await shown();
    expect(asked()).toHaveLength(2);
  });

  it('資料夾在電腦上、路徑跑出專案：直接說，不送請求', async () => {
    const { rerender } = render(<Reply text="![圖](renders/a.png)" pictures={{ ...project, onComputer: true }} />);
    expect(screen.getByText('這張圖在你的電腦上，請直接開資料夾看')).toBeInTheDocument();
    rerender(<Reply text="![圖](../a.png)" />);
    expect(screen.getByText('路徑不在這個專案裡')).toBeInTheDocument();
    expect(asked()).toEqual([]);
  });

  it('內容壞掉的圖：打不開的說明，不是破圖', async () => {
    render(<Reply text="![圖](renders/a.png)" />);
    fireEvent.error(await shown());
    expect(screen.getByText('這張圖打不開（檔案可能壞了）')).toBeInTheDocument();
    expect(screen.queryByRole('img')).toBeNull();
  });

  it('路徑裡看不見的字寫成跳脫碼', async () => {
    answer = () => refused(422, 'VALIDATION_ERROR', 'missing');
    render(<Reply text={`![圖](a${String.fromCodePoint(0x202e)}gnp.png)`} />);
    expect(await screen.findByText('a\\u202egnp.png')).toBeInTheDocument();
  });

  it.each([[4_000, false], [6_000, true]])('檔案比回覆完成晚 %i 毫秒：標「之後改過」＝%s', async (later, marked) => {
    render(<Reply text="![圖](renders/a.png)" writtenAt={FILE_TIME - later} />);
    await shown();
    expect(screen.queryByText('之後改過') !== null).toBe(marked);
  });

  it('還沒寫完的回覆不標', async () => {
    render(<Reply text="![圖](renders/a.png)" />);
    await shown();
    expect(screen.queryByText('之後改過')).toBeNull();
  });

  it('串流時一直加字、到寫完：只抓一次，同一個圖片節點', async () => {
    const text = '先看這張：\n\n![圖](renders/a.png)\n\n';
    const { rerender } = render(<Reply text={text} />);
    const img = await shown();
    for (let i = 1; i <= 50; i += 1) rerender(<Reply text={`${text}${'字'.repeat(i)}`} pictures={{ ...project }} />);
    expect(await shown()).toBe(img);
    rerender(<Reply text={`${text}${'字'.repeat(50)}`} writtenAt={FILE_TIME} />);
    expect(await shown()).toBe(img);
    expect(asked()).toHaveLength(1);
  });

  it('寫到一半的還不算圖，不會抓寫一半的路徑', () => {
    const { rerender } = render(<Reply text="![圖](renders/a" />);
    rerender(<Reply text="![圖](renders/a.png" />);
    expect(asked()).toEqual([]);
  });

  it('先佔住縮圖的最高高度，知道長寬後換成圖的大小', async () => {
    const { container } = render(<Reply text="![圖](renders/a.png)" />);
    expect(container.querySelector('.h-96')).not.toBeNull();
    const img = await shown();
    expect(container.querySelector('.h-96')).not.toBeNull(); // 圖還沒解出來，高度先不縮
    Object.defineProperties(img, { naturalWidth: { value: 1536 }, naturalHeight: { value: 768 } });
    fireEvent.load(img);
    expect(container.querySelector('.h-96')).toBeNull();
    expect([img.width, img.height]).toEqual([732, 366]); // 加上外框與「之後改過」那一行不超過佔住的 384
  });

  /** 真的瀏覽器才有的「進到畫面」：叫第幾個進來由測試決定。 */
  function watchScreen() {
    const watching: { see: () => void }[] = [];
    vi.stubGlobal('IntersectionObserver', class {
      constructor(callback: (entries: { isIntersecting: boolean }[]) => void) {
        watching.push({ see: () => callback([{ isIntersecting: true }]) });
      }
      observe() {}
      disconnect() {}
    });
    return watching;
  }

  it('進到畫面才抓；工作結束後，畫面外的不送', async () => {
    const watching = watchScreen();
    render(<Reply text={'![一](a.png)\n\n![二](b.png)'} />);
    act(() => signalWorkEnded());
    expect(asked()).toEqual([]);
    act(() => watching[0].see());
    await shown();
    expect(asked()).toEqual(['/v1/ui/projects/p%201/image?path=a.png']);
  });

  it('捲走時是「找不到」，之後檔案出現了：捲回來會再問一次', async () => {
    const watching = watchScreen();
    answer = () => refused(422, 'VALIDATION_ERROR', 'missing');
    const first = render(<Reply text="![圖](a.png)" />);
    act(() => watching[0].see());
    await screen.findByText('找不到這張圖（可能改名或刪掉了）');
    first.unmount();
    act(() => signalWorkEnded());
    answer = () => picture();
    render(<Reply text="![圖](a.png)" />);
    expect(screen.getByText('找不到這張圖（可能改名或刪掉了）')).toBeInTheDocument(); // 先顯示手上的
    act(() => watching[1].see());
    await shown();
  });

  it('圖在連結裡：點圖是放大，不跟著開連結', async () => {
    const followed = vi.fn();
    render(<div onClick={followed}><Reply text="[![圖](renders/a.png)](https://example.com)" /></div>);
    await shown();
    expect(fireEvent.click(screen.getByRole('button', { name: '圖' }))).toBe(false); // preventDefault
    expect(followed).not.toHaveBeenCalled();
    expect(openPicture).toHaveBeenCalled();
  });

  it('外部圖片照舊不載入；反斜線路徑被 Markdown 清掉網址，也是同一句', () => {
    render(<Reply text={'![x](https://evil.example/a.png)\n\n![y](C:%5Cx.png)'} />);
    expect(screen.getAllByText('外部圖片（未載入）')).toHaveLength(2);
    expect(asked()).toEqual([]);
  });

  it('沒有專案的對話：相對路徑載入失敗時換成文字，不留破圖', () => {
    render(<Reply text="![圖](renders/a.png)" pictures={null} />);
    fireEvent.error(screen.getByRole('img'));
    expect(screen.getByText('這張圖打不開（檔案可能壞了）')).toBeInTheDocument();
    expect(asked()).toEqual([]);
  });
});
