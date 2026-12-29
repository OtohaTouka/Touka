/**
 * 回覆裡的專案圖片（ADR-0392）：每一種拿不到的樣子都說得清楚、「之後改過」、串流時不重抓也不換節點、
 * 進到畫面才抓、段落裡沒有 div、在連結裡點圖是放大。圖從假的後端來，抓圖的 hook 是真的。
 */
import React from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { SafeMarkdown } from '../SafeMarkdown';
import { MessageItem } from '@/components/chat/MessageItem';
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
const picture = (body = 'one', type = 'image/png') =>
  new Response(body, { headers: { 'Content-Type': type, 'X-Touka-Image-Version': 'v1', 'Last-Modified': WRITTEN } });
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
  window.localStorage.clear();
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
    const { container } = render(<Reply text="![第三輪](renders/a.png)" />);
    expect(await screen.findByText(words)).toBeInTheDocument();
    expect(screen.getByText('renders/a.png')).toBeInTheDocument();
    expect(screen.getByText('第三輪')).toBeInTheDocument(); // 靈魂寫的說明也留著：看不到圖時只剩它說得出是哪一張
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

  it('上次沒畫完的向量圖：說明白，按「再試一次」才畫', async () => {
    window.localStorage.setItem('touka_picture_drawing:/v1/ui/projects/p%201/image?path=a.svg', 'true');
    answer = () => picture('one', 'image/svg+xml');
    render(<Reply text="![標誌](a.svg)" />);
    expect(await screen.findByText('這張圖上次沒有畫完，可能會讓網頁停住')).toBeInTheDocument();
    expect(screen.queryByRole('img')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '再試一次' }));
    const logo = await screen.findByRole('img', { name: '標誌' });
    expect(logo).toHaveAttribute('elementtiming', '/v1/ui/projects/p%201/image?path=a.svg'); // 瀏覽器才會說畫好了
    fireEvent.load(logo);
    expect(window.localStorage.length).toBe(1); // 載入好了還不算
    fireEvent(window, new Event('pagehide'));
    expect(window.localStorage.length).toBe(0);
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

  /** 對話裡的一則回覆，圖拿到了才回來；回傳有沒有標「之後改過」。 */
  const changedInChat = async (reply: object) => {
    const msg = { id: 'a', role: 'assistant', content: '![圖](renders/a.png)', childrenIds: [], ...reply };
    render(
      <ProjectPictures.Provider value={project}>
        <MessageItem {...({
          msg, history: { messages: { a: msg }, currentId: 'a' }, isSending: false, isIDE: false, editingMessageId: null,
          editValue: '', openedWith: { current: '' },
        } as unknown as React.ComponentProps<typeof MessageItem>)} />
      </ProjectPictures.Provider>,
    );
    await waitFor(() => expect(screen.getByRole<HTMLImageElement>('img', { name: '圖' }).src).toBe(ONE));
    return screen.queryByText('之後改過') !== null;
  };

  it.each([
    [FILE_TIME - 6_000, true],
    [(FILE_TIME - 6_000) / 1000, true], // 匯入的舊紀錄是秒
    [FILE_TIME, false],
    [FILE_TIME / 1000, false],
    [undefined, false], // 還在寫
  ])('對話裡的回覆把自己寫完的時間交給圖（%s）：標「之後改過」＝%s', async (timestamp, marked) => {
    expect(await changedInChat({ timestamp })).toBe(marked);
  });

  // 晚一點才接回的回覆（ADR-0364），存的是那一輪開始的時間；圖是在步驟裡畫的
  it.each([
    ['最後一個步驟做完之前畫好的', FILE_TIME - 60_000, [FILE_TIME - 50_000, FILE_TIME + 1_000], false],
    ['中間那個步驟最晚做完', FILE_TIME - 60_000, [FILE_TIME + 1_000, undefined], false],
    ['步驟都做完之後才又改過', FILE_TIME - 60_000, [FILE_TIME - 50_000, FILE_TIME - 6_000], true],
    ['步驟沒有存完成時間（舊回覆）', FILE_TIME - 60_000, [undefined], true],
    ['存的時間比步驟晚：照存的', FILE_TIME, [FILE_TIME - 50_000], false],
    ['還在寫', undefined, [FILE_TIME - 50_000], false],
  ])('接回的回覆，%s：看步驟做完的時間', async (_name, timestamp, times, marked) => {
    const steps = times.map((finishedAt, i) => ({ id: `s${i}`, tool: 'execute_command', status: 'success', finishedAt }));
    expect(await changedInChat({ timestamp, steps })).toBe(marked);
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

  it.each([
    ['image/svg+xml', [366, 366]], // 只寫比例的向量圖，瀏覽器說它是 150：放大不會糊，照縮圖的高度畫
    ['image/png', [150, 150]],
  ])('比縮圖小的圖（%s）', async (type, shownSize) => {
    answer = () => picture('one', type);
    render(<Reply text="![圖](renders/a)" />);
    const img = await screen.findByRole<HTMLImageElement>('img');
    Object.defineProperties(img, { naturalWidth: { value: 150 }, naturalHeight: { value: 150 } });
    fireEvent.load(img);
    expect([img.width, img.height]).toEqual(shownSize);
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

  it.each([
    ['renders/第%203%20輪.png', null, '這裡顯示不出這張圖；專案裡的圖，要在有專案的對話才看得到', 'renders/第 3 輪.png'],
    ['/app/workspace/game/a.png', project, '這裡顯示不出這張圖；專案裡的圖，路徑要從專案資料夾寫起（例如 renders/a.png）', '/app/workspace/game/a.png'],
    ['/v1/outputs/Soul/100%.png', project, '這裡顯示不出這張圖；專案裡的圖，路徑要從專案資料夾寫起（例如 renders/a.png）', '/v1/outputs/Soul/100%.png'],
  ])('不是專案的圖（%s）載入失敗：說得出為什麼與是哪一張，不說檔案壞了', (address, pictures, words, written) => {
    render(<Reply text={`![第三輪](${address})`} pictures={pictures} />);
    fireEvent.error(screen.getByRole('img'));
    expect(screen.queryByRole('img')).toBeNull();
    for (const text of [words, '第三輪', written]) expect(screen.getByText(text)).toBeInTheDocument();
    expect(screen.queryByText('這張圖打不開（檔案可能壞了）')).toBeNull();
    expect(screen.queryByRole('button')).toBeNull();
    expect(asked()).toEqual([]);
  });

  it('前一張載入失敗，換成另一張時照常顯示', () => {
    const { rerender } = render(<Reply text="![圖](/a.png)" />);
    fireEvent.error(screen.getByRole('img'));
    rerender(<Reply text="![圖](/b.png)" />);
    expect(screen.getByRole('img')).toHaveAttribute('src', expect.stringMatching(/\/b\.png$/));
  });
});
