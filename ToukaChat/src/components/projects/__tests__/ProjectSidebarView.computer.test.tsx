/**
 * 右側欄：資料夾在電腦上的專案（ADR-0378）。Touka 碰不到它的檔案，所以不讀檔案樹、git 與授權；
 * 改說用哪些資料夾、這段對話的靈魂還缺什麼。右側欄收起來就不問小幫手。
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, render, screen } from '@testing-library/react';
import i18n from '@/lib/i18n';
import type { LocalHelperFolders } from '@/hooks/settings/useLocalHelperFolders';
import type { LocalFolderView, Project } from '@/lib/types';
import ProjectSidebarView from '../ProjectSidebarView';

const audit = { id: 1, tool_name: 'file_edit', summary: '改了檔案', timestamp: 0 };
const fetchProjectOverview = vi.fn<(id: string) => Promise<unknown>>(async (id) => ({ project: { id, name: 'Games', root_path: '' }, recent_audits: [audit], sessions: [], agents: [] }));
const fetchProjectFiles = vi.fn(async () => []);
const rules = vi.fn();
const askedFolders = vi.fn();
const askedLease = vi.fn();
let project: Project;
let projects: Project[] | undefined;
let active = 's1';
let chat: Record<string, unknown> = {};
let role: string;
let read: LocalHelperFolders;
let lease: { kind: string; data?: { state: string } };

vi.mock('@/contexts/AuthContext', () => ({ useAuth: () => ({ user: { role } }) }));
vi.mock('@/hooks/settings/useLocalHelperFolders', () => ({
  useLocalHelperFolders: (enabled: boolean) => { askedFolders(enabled); return read; },
}));
vi.mock('@/hooks/settings/useLocalLease', () => ({
  useLocalLease: (enabled: boolean) => { askedLease(enabled); return { lease }; },
}));
vi.mock('@/lib/providers/ProjectProvider', () => ({ useProjects: () => ({ projects: projects ?? [project], refreshProjects: vi.fn() }) }));
vi.mock('@/hooks/useProjects', () => ({ useProjects: () => ({ fetchProjectOverview, fetchProjectFiles }) }));
vi.mock('@/lib/providers/ChatProvider', () => ({ useChat: () => ({ activeSessionId: active, handleSwitchSession: vi.fn() }) }));
vi.mock('@/lib/providers/SessionActivityProvider', () => ({ useSessionActivity: () => ({ statusOf: () => 'idle' }) }));
vi.mock('@/lib/providers/SessionListProvider', () => ({
  useSessionList: () => ({ sessions: [{ id: 's1', project_id: 'p1', agent_id: 'Mika', ...chat }, { id: 's2', project_id: 'gone', agent_id: 'Mika' }] }),
}));
vi.mock('../WorkspaceSettings', () => ({ default: () => null }));
vi.mock('../ProjectReviewerRules', () => ({ default: (props: { canImport?: boolean }) => { rules(props.canImport); return <p>審查規則</p>; } }));
vi.mock('../ProjectReviewGrants', () => ({ default: () => <p>不用再問的事</p> }));
vi.mock('../GitPanel', () => ({ default: () => <p>git 面板</p> }));

const A = { key: 'a'.repeat(64), name: 'ComfyUI' };
const B = { key: 'b'.repeat(64), name: 'models' };
const open = (one: typeof A, more: Partial<LocalFolderView> = {}): LocalFolderView =>
  ({ id: one.key, name: one.name, path: `x/${one.name}`, writable: false, usable: true, executable: false, souls: [], ...more });
const listed = (folders: LocalFolderView[], missing: string[] = [], shared = false): LocalHelperFolders => ({
  kind: 'loaded',
  data: {
    state: 'ok', exposed: false, folders, omitted: 0, souls_unreadable: false, projects_unread: false,
    choices: [{ id: 'Mika', shared, missing_tools: missing }, { id: 'Other', shared: false, missing_tools: ['local_files', 'local_terminal'] }],
  },
});
const p = (key: string, options?: Record<string, unknown>) => i18n.t(`projects.place.${key}`, options);
const LACKS = ['apart', 'shared', 'files_tool', 'program_tool', 'lease', 'lease_stuck'];
const lacks = (key: string) => screen.queryByText(p(`lacks.${key}`, { soul: 'Mika' }));
const show = (isOpen = true) => act(async () => { render(<ProjectSidebarView isOpen={isOpen} />); });

beforeEach(() => {
  vi.clearAllMocks();
  project = { id: 'p1', name: 'Games', root_path: '', description: '', updatedAt: 0, on_computer: true, owned_by: 'you', computer_folders: [A, B] };
  projects = undefined;
  active = 's1';
  chat = {};
  role = 'admin';
  read = listed([open(A, { executable: true, writable: true }), open(B)]);
  lease = { kind: 'loaded', data: { state: 'active' } };
});

describe('右側欄：在電腦上的專案', () => {
  it('寫資料夾；不讀檔案，沒有 git、授權、最近的變更；審查規則還在但不能從 AGENTS.md 帶入', async () => {
    await show();
    expect(screen.getAllByRole('listitem').map((one) => one.textContent)).toEqual([
      `ComfyUI${p('way.executable')}`, `models${p('way.read_only')}`,
    ]);
    expect(fetchProjectFiles).not.toHaveBeenCalled();
    expect(screen.queryByText('git 面板')).not.toBeInTheDocument();
    expect(screen.queryByText('不用再問的事')).not.toBeInTheDocument();
    expect(screen.queryByText('改了檔案')).not.toBeInTheDocument();
    expect(screen.getByText('審查規則')).toBeInTheDocument();
    expect(rules).toHaveBeenLastCalledWith(false);
    expect(LACKS.filter(lacks)).toEqual([]);
  });

  it('在 Touka 裡的專案：照舊，不問小幫手', async () => {
    project = { ...project, root_path: '/ws/games', on_computer: false, computer_folders: undefined };
    await show();
    expect(fetchProjectFiles).toHaveBeenCalledTimes(1);
    expect(screen.getByText('git 面板')).toBeInTheDocument();
    expect(screen.getByText('不用再問的事')).toBeInTheDocument();
    expect(rules).toHaveBeenLastCalledWith(true);
    expect(askedFolders).not.toHaveBeenCalled();
  });

  it.each([
    ['兩個工具都沒勾', ['local_files', 'local_terminal'], ['files_tool', 'program_tool']],
    ['只差看檔案的', ['local_files'], ['files_tool']],
    ['只差跑程式的', ['local_terminal'], ['program_tool']],
  ])('這段對話的靈魂%s：說缺哪一個', async (_name, missing, expected) => {
    read = listed([open(A, { executable: true }), open(B)], missing);
    await show();
    expect(['files_tool', 'program_tool'].filter((one) => lacks(one))).toEqual(expected);
  });

  it('靈魂還有別的擁有者：只說這個，不叫人去勾工具或開租約', async () => {
    read = listed([open(A, { executable: true }), open(B)], ['local_files', 'local_terminal'], true);
    lease = { kind: 'loaded', data: { state: 'none' } };
    await show();
    expect(LACKS.filter(lacks)).toEqual(['shared']);
  });

  it.each([['無痕', { incognito: true }], ['群聊', { agent_id: 'ToukaGroup' }]])(
    '%s對話用不到：只說這個，不叫人去勾工具或開租約', async (_name, kind) => {
      chat = kind;
      read = listed([open(A, { executable: true }), open(B)], ['local_files', 'local_terminal']);
      lease = { kind: 'loaded', data: { state: 'none' } };
      await show();
      expect(LACKS.filter(lacks)).toEqual(['apart']);
    });

  it.each([[true, ['files_tool']], [false, []]])(
    '只有能跑程式的資料夾，少勾 local_files：小幫手看得到裡面（%s）才提', async (sets_workspaces, expected) => {
      read = listed([open(A, { executable: true })], ['local_files']);
      if (read.kind === 'loaded') read.data.sets_workspaces = sets_workspaces;
      project = { ...project, computer_folders: [A] };
      await show();
      expect(LACKS.filter(lacks)).toEqual(expected);
    });

  it('沒有能跑程式的資料夾：不提跑程式的工具，也不問租約', async () => {
    read = listed([open(A), open(B)], ['local_files', 'local_terminal']);
    lease = { kind: 'loaded', data: { state: 'none' } };
    await show();
    expect(lacks('files_tool')).toBeInTheDocument();
    expect(lacks('program_tool')).toBeNull();
    expect(lacks('lease')).toBeNull();
    expect(askedLease.mock.calls.some(([enabled]) => enabled)).toBe(false);
  });

  it.each([
    ['沒開', { kind: 'loaded', data: { state: 'none' } }, ['lease']],
    ['結束了', { kind: 'loaded', data: { state: 'ended' } }, ['lease']],
    ['暫停中', { kind: 'loaded', data: { state: 'paused' } }, ['lease_stuck']],
    ['看不到狀態', { kind: 'loaded', data: { state: 'unknown' } }, ['lease_stuck']],
    ['開著', { kind: 'loaded', data: { state: 'active' } }, []],
    ['還在讀', { kind: 'loading' }, []],
    ['讀不到', { kind: 'failed' }, []],
  ])('租約%s', async (_name, state, said) => {
    lease = state;
    await show();
    expect(LACKS.filter(lacks)).toEqual(said);
  });

  it('右側欄收起來：不問小幫手', async () => {
    await show(false);
    expect(askedFolders).toHaveBeenCalled();
    expect(askedFolders.mock.calls.some(([enabled]) => enabled)).toBe(false);
    expect(askedLease.mock.calls.some(([enabled]) => enabled)).toBe(false);
  });

  it.each([
    ['被降級的主人', 'user', { owned_by: 'you' as const }, true],
    ['別人的專案', 'admin', { owned_by: 'someone_else' as const, computer_folders: undefined }, false],
  ])('%s：不問小幫手，也不猜缺什麼', async (_name, who, more, saysWhy) => {
    role = who;
    project = { ...project, ...more };
    read = { kind: 'loading' };
    await show();
    expect(askedFolders.mock.calls.some(([enabled]) => enabled)).toBe(false);
    expect(screen.queryByText(p('helper.not_admin')) !== null).toBe(saysWhy);
    expect(LACKS.filter(lacks)).toEqual([]);
  });

  it.each([
    ['剛開、還沒說話的對話：先提醒開租約', undefined, ['lease']],
    ['用一般模型的對話：不叫人開租約，開了也用不到', 'gemini-pro', []],
  ])('%s', async (_name, agent_id, expected) => {
    chat = { agent_id };
    read = listed([open(A, { executable: true }), open(B)], []);
    lease = { kind: 'loaded', data: { state: 'none' } };
    await show();
    expect(LACKS.filter(lacks)).toEqual(expected);
  });

  it('清單還沒讀到、專案在電腦上：不畫空的路徑框', async () => {
    projects = [];
    fetchProjectOverview.mockResolvedValue({ project: { id: 'p1', name: 'Games', root_path: '' }, recent_audits: [], sessions: [], agents: [] });
    await show();
    const heading = screen.getByRole('heading', { name: 'Games' });
    expect(heading.parentElement?.parentElement?.children).toHaveLength(1); // 只有標題那一列
  });

  it('換到讀不到的專案：不留著上一個的名稱和對話，說讀不到', async () => {
    projects = [];
    const seen = { id: 'other', title: '上一個專案的對話', updatedAt: 0 };
    fetchProjectOverview.mockImplementation(async (id) => (id === 'gone' ? null
      : { project: { id, name: 'Games', root_path: '/ws/games' }, recent_audits: [], sessions: [seen], agents: ['Mika'] }));
    let view: ReturnType<typeof render> | undefined;
    await act(async () => { view = render(<ProjectSidebarView isOpen />); });
    expect(screen.getByRole('heading', { name: 'Games' })).toBeInTheDocument();
    active = 's2';
    await act(async () => { view?.rerender(<ProjectSidebarView isOpen />); });
    expect(screen.getByRole('heading', { name: p('gone') })).not.toHaveClass('truncate'); // 截掉後半句就只剩「不在了」
    expect(screen.queryByText('/ws/games')).not.toBeInTheDocument();
    expect(screen.queryByText('上一個專案的對話')).not.toBeInTheDocument();
  });
});
