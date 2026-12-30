/**
 * 存專案被拒絕時帶回錯誤碼與原因（ADR-0332：專用空間的登記規則），畫面才說得出為什麼；
 * 讀不到錯誤內容（代理的錯誤頁、斷線）時兩個都沒有。
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { act, renderHook } from '@testing-library/react';
import { fetchTouka } from '@/lib/connections';
import { useProjects } from '../useProjects';

vi.mock('@/lib/connections', () => ({
  getActiveProxyUrl: () => 'http://proxy.test',
  fetchTouka: vi.fn(),
}));

const PROJECT = { id: 'proj-1', name: 'repo', root_path: '/app/workspace/touka-projects/repo', description: '' };

const reply = (status: number, body: unknown) =>
  new Response(typeof body === 'string' ? body : JSON.stringify(body), { status });

async function save() {
  const { result } = renderHook(() => useProjects());
  let outcome: Awaited<ReturnType<typeof result.current.saveProject>> | undefined;
  await act(async () => {
    outcome = await result.current.saveProject(PROJECT);
  });
  return outcome;
}

describe('useProjects.saveProject 的結果', () => {
  beforeEach(() => vi.mocked(fetchTouka).mockReset());

  it('成功 → ok，不自己重抓清單（清單在 ProjectProvider，由專案頁重抓）', async () => {
    vi.mocked(fetchTouka).mockResolvedValueOnce(reply(200, { still_stopping: 2, unseen: false }));
    expect(await save()).toEqual({ ok: true, left: { still_stopping: 2, unseen: false } });
    expect(vi.mocked(fetchTouka).mock.calls.map((call) => call[1])).toEqual([
      '/v1/ui/projects/save',
    ]);
  });

  it('被拒絕的形狀 → 帶回驗證錯誤與原因', async () => {
    vi.mocked(fetchTouka).mockResolvedValueOnce(
      reply(422, { detail: { code: 'VALIDATION_ERROR', id: 3001, reason: 'project_not_top_level' } }),
    );
    expect(await save()).toEqual({ ok: false, code: 'VALIDATION_ERROR', reason: 'project_not_top_level' });
  });

  it('資料夾已是別的專案 → 帶回錯誤碼', async () => {
    vi.mocked(fetchTouka).mockResolvedValueOnce(
      reply(409, { detail: { code: 'PROJECT_FOLDER_TAKEN', id: 1225 } }),
    );
    expect(await save()).toEqual({ ok: false, code: 'PROJECT_FOLDER_TAKEN', reason: undefined });
  });

  it('不是 Touka 的錯誤內容（代理的錯誤頁）→ 沒有錯誤碼與原因', async () => {
    vi.mocked(fetchTouka).mockResolvedValueOnce(reply(502, '<html>bad gateway</html>'));
    expect(await save()).toEqual({ ok: false, code: undefined, reason: undefined });
  });

  it('斷線 → 只有 ok: false', async () => {
    vi.mocked(fetchTouka).mockRejectedValueOnce(new TypeError('Failed to fetch'));
    expect(await save()).toEqual({ ok: false });
  });
});

describe('useProjects.fetchProjectPlace（ADR-0378）', () => {
  beforeEach(() => vi.mocked(fetchTouka).mockReset());
  const PLACE = { where: 'touka', chosen: false, folders: [], main: null, touka_root: '/ws/a', seen: 's' };
  const refused = (reason?: string) => ({ detail: { code: 'AUTH_PERMISSION_DENIED', id: 1, reason } });

  it.each([
    ['主人', 200, PLACE, { kind: 'mine', place: PLACE }],
    ['別人的', 403, refused('not_your_project'), { kind: 'theirs' }],
    ['沒有主人的', 403, refused('project_has_no_owner'), { kind: 'nobodys' }],
    ['不在了，或不能看', 403, refused(), { kind: 'gone' }],
    ['讀不到', 500, { detail: { code: 'SYSTEM_ERROR', id: 1, reason: 'place_unknown' } }, { kind: 'failed' }],
  ])('%s', async (_name, status, body, expected) => {
    vi.mocked(fetchTouka).mockResolvedValueOnce(reply(status, body));
    const { result } = renderHook(() => useProjects());
    expect(await result.current.fetchProjectPlace('p 1')).toEqual(expected);
    expect(vi.mocked(fetchTouka).mock.calls[0][1]).toBe('/v1/ui/projects/p%201/place');
  });

  it('斷線：讀不到', async () => {
    vi.mocked(fetchTouka).mockRejectedValueOnce(new TypeError('Failed to fetch'));
    const { result } = renderHook(() => useProjects());
    expect(await result.current.fetchProjectPlace('p1')).toEqual({ kind: 'failed' });
  });
});

describe('useProjects 讀專案頁的內容', () => {
  beforeEach(() => vi.mocked(fetchTouka).mockReset());

  it('被拒絕的回應不當成內容：概覽是 null、檔案是空的', async () => {
    vi.mocked(fetchTouka).mockImplementation(async () => reply(409, { detail: { code: 'PROJECT_ON_COMPUTER' }, tree: ['x'] }));
    const { result } = renderHook(() => useProjects());
    expect(await result.current.fetchProjectOverview('p1')).toBeNull();
    expect(await result.current.fetchProjectFiles('p1')).toEqual([]);
  });
});

describe('useProjects.createProjectInNewFolder（ADR-0395）', () => {
  beforeEach(() => vi.mocked(fetchTouka).mockReset());
  const WANTED = { name: '遊戲', description: '', folder: 'my-game' };
  const create = () => renderHook(() => useProjects()).result.current.createProjectInNewFolder(WANTED);

  it('建好：只送名稱、說明、資料夾名稱，編號由伺服器給', async () => {
    vi.mocked(fetchTouka).mockResolvedValueOnce(reply(200, { project_id: 'proj-1', root_path: '/w/touka-projects/my-game' }));
    expect(await create()).toEqual({ ok: true });
    const [, path, init] = vi.mocked(fetchTouka).mock.calls[0];
    expect([path, init?.method, JSON.parse(String(init?.body))]).toEqual(['/v1/ui/projects/new-folder', 'POST', WANTED]);
  });

  it('被拒絕：帶回錯誤碼與原因', async () => {
    vi.mocked(fetchTouka).mockResolvedValueOnce(reply(409, { detail: { code: 'PROJECT_FOLDER_NOT_CREATED', id: 1317, reason: 'space_full' } }));
    expect(await create()).toEqual({ ok: false, code: 'PROJECT_FOLDER_NOT_CREATED', reason: 'space_full' });
  });

  it('斷線：兩個都沒有', async () => {
    vi.mocked(fetchTouka).mockRejectedValueOnce(new TypeError('Failed to fetch'));
    expect(await create()).toEqual({ ok: false });
  });
});

describe('useProjects.fetchProjectSpace', () => {
  beforeEach(() => vi.mocked(fetchTouka).mockReset());
  const CAN = { available: true, reason: null };
  const CANNOT = { available: false, reason: 'no_space' };

  it.each([
    ['有專用空間', 200, { workspace_root: '/w', project_space: '/w/touka-projects', new_folder: CAN }, { space: '/w/touka-projects', newFolder: CAN }],
    ['沒有專用空間', 200, { workspace_root: 'D:/Work', project_space: null, new_folder: CANNOT }, { space: null, newFolder: CANNOT }],
    ['舊後端不會建新資料夾', 200, { workspace_root: '/w', project_space: '/w/touka-projects' }, { space: '/w/touka-projects', newFolder: null }],
    ['舊後端兩欄都沒有', 200, { workspace_root: '/w' }, { space: null, newFolder: null }],
    ['被拒絕', 403, { project_space: '/x' }, null],
  ])('%s', async (_name, status, body, expected) => {
    vi.mocked(fetchTouka).mockResolvedValueOnce(reply(status, body));
    const { result } = renderHook(() => useProjects());
    expect(await result.current.fetchProjectSpace()).toEqual(expected);
    expect(vi.mocked(fetchTouka).mock.calls[0][1]).toBe('/v1/ui/settings/workspace');
  });

  it('斷線：null', async () => {
    vi.mocked(fetchTouka).mockRejectedValueOnce(new Error('network down'));
    const { result } = renderHook(() => useProjects());
    expect(await result.current.fetchProjectSpace()).toBeNull();
  });
});
