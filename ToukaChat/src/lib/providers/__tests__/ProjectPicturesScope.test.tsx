/**
 * 目前對話的專案圖片（ADR-0386）：清單每段字都變、專案沒變時不重畫；整頁一個放大畫面，訊息被卸載也還在；
 * 檔名、符合畫面與原尺寸、存檔（不是圖片網址）、Esc 關閉；佔位專案當成沒有專案。
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { ProjectPicturesScope } from '../ProjectPicturesScope';
import { useProjectPictures } from '@/lib/projectPictures';

const state = vi.hoisted(() => ({
  sessions: [] as { id: string; project_id?: string | null }[],
  projects: [] as { id: string; on_computer?: boolean }[],
  fetchTouka: vi.fn(), scope: {},
}));
vi.mock('../SessionListProvider', () => ({ useSessionList: () => ({ sessions: state.sessions }) }));
vi.mock('../ChatProvider', () => ({ useChat: () => ({ activeSessionId: 's1' }) }));
vi.mock('../ProjectProvider', () => ({ useProjects: () => ({ projects: state.projects }) }));
vi.mock('@/lib/connections', () => ({
  captureRequestScope: () => state.scope, isRequestScopeCurrent: () => true, subscribeCredentialScope: () => () => {},
  fetchTouka: state.fetchTouka,
}));
const saved = vi.hoisted(() => ({ blob: vi.fn() }));
vi.mock('@/lib/export-utils', () => ({ saveBlob: saved.blob }));

const BYTES = [0x89, 0x50, 0x00, 0xff, 0x0a];
const drew = vi.fn<(value: ReturnType<typeof useProjectPictures>) => void>();
const seen = () => drew.mock.lastCall?.[0];
function Probe() {
  const pictures = useProjectPictures();
  drew(pictures);
  return <button type="button" onClick={() => pictures?.openPicture('renders/第 3 輪.png')}>開</button>;
}
const probe = <Probe />; // 固定的元素：只有 context 變了才會重畫
const page = (child: React.ReactNode = probe) => <ProjectPicturesScope>{child}</ProjectPicturesScope>;

beforeEach(() => {
  drew.mockReset();
  state.sessions = [{ id: 's1', project_id: 'p1' }];
  state.projects = [{ id: 'p1' }];
  saved.blob.mockReset();
  state.fetchTouka.mockReset().mockImplementation(async () => new Response(new Uint8Array(BYTES), {
    headers: { 'Content-Type': 'image/png', 'X-Touka-Image-Version': 'v1' },
  }));
});

describe('ProjectPicturesScope', () => {
  it('對話清單與專案清單換新、專案沒變：裡面的不重畫；換專案才變', () => {
    const { rerender } = render(page());
    expect(seen()).toMatchObject({ projectId: 'p1', onComputer: false });
    state.sessions = [{ id: 's1', project_id: 'p1' }];
    state.projects = [{ id: 'p1' }];
    rerender(page());
    expect(drew).toHaveBeenCalledTimes(1);
    state.projects = [{ id: 'p1', on_computer: true }];
    rerender(page());
    expect(seen()).toMatchObject({ onComputer: true });
  });

  it.each([null, undefined, 'default'])('對話的專案是 %j：當成沒有專案', (id) => {
    state.sessions = [{ id: 's1', project_id: id }];
    render(page());
    expect(seen()).toBeNull();
  });

  it('打開、換大小、存檔、Esc 關閉；叫它開的那則訊息不在了，畫面還在', async () => {
    const { rerender } = render(page());
    fireEvent.click(screen.getByRole('button', { name: '開' }));
    const dialog = await screen.findByRole('dialog', { name: '第 3 輪.png' });
    const img = await screen.findByRole<HTMLImageElement>('img', { name: '第 3 輪.png' });
    expect(img.src).toBe(`data:image/png;base64,${btoa(String.fromCharCode(...BYTES))}`);
    expect(state.fetchTouka).toHaveBeenCalledTimes(1);
    rerender(page(null));
    expect(dialog).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: '原尺寸' }));
    expect(img.className).toContain('max-w-none');
    fireEvent.click(screen.getByRole('button', { name: '符合畫面' }));
    expect(img.className).not.toContain('max-w-none');

    fireEvent.click(screen.getByRole('button', { name: '存檔' }));
    const [blob, name] = saved.blob.mock.calls[0] as [Blob, string];
    expect(name).toBe('第 3 輪.png');
    expect(blob.type).toBe('application/octet-stream'); // 不是圖片類型：在新分頁打開也不會當成網頁或 SVG
    const content = await new Promise((resolve) => {
      const reader = new FileReader();
      reader.onload = () => resolve([...new Uint8Array(reader.result as ArrayBuffer)]);
      reader.readAsArrayBuffer(blob);
    });
    expect(content).toEqual(BYTES); // 一個字節都不差

    act(() => { fireEvent.keyDown(dialog, { key: 'Escape' }); });
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  });

  it('同一張再打開時，先給看過的，並且再問一次有沒有換過', async () => {
    render(page());
    for (const times of [1, 2]) {
      act(() => seen()?.openPicture('again.png'));
      const dialog = await screen.findByRole('dialog', { name: 'again.png' });
      await screen.findByRole('img', { name: 'again.png' });
      await waitFor(() => expect(state.fetchTouka).toHaveBeenCalledTimes(times));
      act(() => { fireEvent.keyDown(dialog, { key: 'Escape' }); });
      await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    }
    expect(state.fetchTouka.mock.calls.map(([, path]) => String(path).includes('since=v1'))).toEqual([false, true]);
  });

  it('關掉後焦點回到原本按的地方', async () => {
    render(page());
    const opener = screen.getByRole('button', { name: '開' });
    opener.focus();
    fireEvent.click(opener);
    fireEvent.click(await screen.findByRole('button', { name: '關閉' }));
    await waitFor(() => expect(opener).toHaveFocus());
  });

  it('拿不到時在放大畫面說原因，可以再試；檔名看不見的字寫成跳脫碼', async () => {
    state.fetchTouka.mockImplementation(async () => new Response(JSON.stringify({ detail: { code: 'SYSTEM_ERROR' } }), { status: 500 }));
    render(page());
    act(() => seen()?.openPicture(`renders/a${String.fromCodePoint(0x202e)}gnp.png`));
    expect(await screen.findByRole('dialog', { name: 'a\\u202egnp.png' })).toBeInTheDocument();
    expect(await screen.findByText('現在讀不到這張圖')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '存檔' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '再試一次' }));
    await waitFor(() => expect(state.fetchTouka).toHaveBeenCalledTimes(2));
  });
});
