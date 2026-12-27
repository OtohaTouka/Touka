/**
 * 右欄的專案分頁跟著專案頁的修改走（彩排後的小修正）：名稱與路徑讀共用的清單；資料夾換了就重讀檔案樹、
 * git 與授權，只改名字或換一段對話不多讀。
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen } from '@testing-library/react';
import i18n from '@/lib/i18n';
import ProjectSidebarView from '../ProjectSidebarView';

const fetchProjectOverview = vi.fn(async (id: string) => ({ project: { id, name: '舊名字', root_path: '/舊' }, recent_audits: [], sessions: [], agents: [] }));
const fetchProjectFiles = vi.fn(async () => []);
const gitMounts = vi.fn();
const refreshProjects = vi.fn();
let projects: { id: string; name: string; root_path: string }[] = [];
let active = 's1';

vi.mock('@/lib/providers/ProjectProvider', () => ({ useProjects: () => ({ projects, refreshProjects }) }));
vi.mock('@/hooks/useProjects', () => ({ useProjects: () => ({ fetchProjectOverview, fetchProjectFiles }) }));
vi.mock('@/lib/providers/ChatProvider', () => ({ useChat: () => ({ activeSessionId: active, handleSwitchSession: vi.fn() }) }));
vi.mock('@/lib/providers/SessionActivityProvider', () => ({ useSessionActivity: () => ({ statusOf: () => 'idle' }) }));
vi.mock('@/lib/providers/SessionListProvider', () => ({
  useSessionList: () => ({ sessions: [{ id: 's1', project_id: 'p1' }, { id: 's2', project_id: 'p2' }] }),
}));
vi.mock('../WorkspaceSettings', () => ({ default: () => null }));
vi.mock('../ProjectReviewerRules', () => ({ default: () => null }));
vi.mock('../ProjectReviewGrants', () => ({ default: ({ refresh }: { refresh: number }) => <p>授權 {refresh}</p> }));
vi.mock('../GitPanel', async () => {
  const { useEffect } = await import('react');
  function GitPanelStub() {
    useEffect(() => { gitMounts(); }, []);
    return null;
  }
  return { default: GitPanelStub };
});

const P1 = { id: 'p1', name: 'GameDev', root_path: '/ws/one' };
const P2 = { id: 'p2', name: 'Other', root_path: '/ws/other' };

async function show(list: typeof projects) {
  projects = list;
  let view: ReturnType<typeof render> | undefined;
  await act(async () => { view = render(<ProjectSidebarView isOpen />); });
  fetchProjectFiles.mockClear();
  gitMounts.mockClear();
  return async (next: typeof projects) => {
    projects = next;
    await act(async () => { view?.rerender(<ProjectSidebarView isOpen />); });
  };
}

/** 載入完成之後，檔案樹與 git 各多讀了幾次 */
const reads = () => [fetchProjectFiles.mock.calls.length, gitMounts.mock.calls.length];

describe('ProjectSidebarView', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    active = 's1';
  });

  it('換專案之後才到的舊回答不算：不寫成讀不到，也不一直轉', async () => {
    let late: (value: { project: { id: string; name: string; root_path: string }; recent_audits: []; sessions: []; agents: [] }) => void = () => {};
    fetchProjectOverview.mockReturnValueOnce(new Promise((resolve) => { late = resolve; }));
    const change = await show([P1]);
    active = 's2'; // 不在清單上的：名稱只能從這次的回答來
    await change([P1]);
    expect(screen.getByRole('heading', { name: '舊名字' })).toBeInTheDocument();
    await act(async () => late({ project: { id: 'p1', name: '晚到的', root_path: '/晚' }, recent_audits: [], sessions: [], agents: [] }));
    expect(screen.getByRole('heading', { name: '舊名字' })).toBeInTheDocument();
  });

  it('換專案、新的還沒讀到：先不畫上一個專案的內容', async () => {
    const change = await show([P1, P2]);
    fetchProjectOverview.mockReturnValueOnce(new Promise(() => {}));
    active = 's2';
    await change([P1]);
    expect(screen.queryByRole('heading')).not.toBeInTheDocument();
  });

  it('改名：馬上是新名字，不重讀檔案', async () => {
    const change = await show([P1, P2]);
    await change([{ ...P1, name: '落磚' }, P2]);
    expect(screen.getByRole('heading', { name: '落磚' })).toBeInTheDocument();
    expect(reads()).toEqual([0, 0]);
  });

  it('按重新整理：共用的清單也重抓（別的分頁改了名字，名稱與路徑才會跟上）', async () => {
    await show([P1, P2]);
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: i18n.t('projects.project_sidebar_view.refresh_project_data') }));
    });
    expect(refreshProjects).toHaveBeenCalledTimes(1);
    expect(fetchProjectFiles).toHaveBeenCalledTimes(1);
  });

  it('換資料夾：新路徑，檔案樹、git 與授權都重讀', async () => {
    const change = await show([P1, P2]);
    await change([{ ...P1, root_path: '/ws/two' }, P2]);
    expect(screen.getByText('/ws/two')).toBeInTheDocument();
    expect(reads()).toEqual([1, 1]);
    expect(screen.getByText('授權 1')).toBeInTheDocument();
  });

  it('清單晚一點才讀到、或暫時空掉：不多讀', async () => {
    const change = await show([]);
    await change([P1]);
    await change([]);
    await change([P1]);
    expect(reads()).toEqual([0, 0]);
  });

  it('換到別的專案的對話：只為換專案讀一次', async () => {
    const change = await show([P1, P2]);
    active = 's2';
    await change([P1, P2]);
    expect(reads()).toEqual([1, 1]);
    expect(screen.getByText('授權 0')).toBeInTheDocument();
  });
});
