/**
 * 專案頁：資料夾在 Touka 裡或電腦上（ADR-0378）。規則本身在 `project_place.test.ts` 逐列釘住，這裡看畫面：
 * 誰看得到選項、什麼時候才問小幫手、缺什麼會說、被改過要重看、存完還有程式沒停要說。
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { toast } from 'sonner';
import i18n from '@/lib/i18n';
import type { LocalHelperFolders } from '@/hooks/settings/useLocalHelperFolders';
import type { ProjectSaveResult } from '@/hooks/useProjects';
import type { PlaceRead } from '@/lib/project_place';
import type { LocalFolderPage, LocalFolderView, LocalWorkspaceProgress, Project, ProjectPlaceView } from '@/lib/types';
import { ProjectsView } from '../ProjectsView';

const saveProject = vi.fn();
const deleteProject = vi.fn();
const downloadProject = vi.fn();
const fetchProjectPlace = vi.fn();
const fetchProjectSpace = vi.fn(async () => null);
const refreshProjects = vi.fn(async () => {});
const refreshSessions = vi.fn();
const handleNewSession = vi.fn();
const confirmToast = vi.fn();
const asked = vi.fn();
const askedAgain = vi.fn();
const fetchTouka = vi.fn();
let projects: Project[] = [];
let role = 'admin';
let read: LocalHelperFolders = { kind: 'loading' };

vi.mock('sonner', () => ({ toast: { error: vi.fn(), success: vi.fn() } }));
vi.mock('@/contexts/AuthContext', () => ({ useAuth: () => ({ user: { role } }) }));
vi.mock('@/hooks/settings/useLocalHelperFolders', () => ({
  useLocalHelperFolders: (enabled: boolean, again: number) => { asked(enabled); askedAgain(again); return read; },
}));
// 電腦上現在沒有租約：表單會問要不要順便開（ADR-0398）
vi.mock('@/hooks/settings/useLocalLease', () => ({
  useLocalLease: () => ({ lease: { kind: 'loaded', data: { state: 'none', blocked: [], paused: [] } } }),
}));
vi.mock('@/lib/connections', async (original) => ({
  ...(await original<object>()), fetchTouka: (...given: unknown[]) => fetchTouka(...given), getActiveProxyUrl: () => 'http://x',
}));
vi.mock('@/lib/providers/ChatProvider', () => ({ useChat: () => ({ handleNewSession }) }));
vi.mock('@/lib/providers/ModelProvider', () => ({ useModels: () => ({ availableModels: ['m'] }) }));
vi.mock('@/hooks/useConfirmToast', () => ({ useConfirmToast: () => ({ confirmToast }) }));
vi.mock('@/lib/providers/SessionListProvider', () => ({ useSessionList: () => ({ refreshSessions }) }));
vi.mock('@/lib/providers/ProjectProvider', () => ({ useProjects: () => ({ projects, isLoading: false, refreshProjects }) }));
vi.mock('@/hooks/useProjects', () => ({
  useProjects: () => ({ saveProject, deleteProject, downloadProject, fetchProjectSpace, fetchProjectPlace }),
}));

type LeavingTouka = NonNullable<ProjectPlaceView['leaving']>;

const A = { key: 'a'.repeat(64), name: 'ComfyUI' };
const B = { key: 'b'.repeat(64), name: 'models' };
const C = { key: 'c'.repeat(64), name: 'old one' };
const BASE: Project = { id: 'p1', name: 'Games', root_path: '/ws/games', description: '', updatedAt: 0 };
const MINE: Project = { ...BASE, root_path: '', on_computer: true, owned_by: 'you', computer_folders: [A, C] };
const open = (one: typeof A, more: Partial<LocalFolderView> = {}): LocalFolderView =>
  ({ id: one.key, name: one.name, path: `x/${one.name}`, writable: false, usable: true, executable: false, souls: [], ...more });
const listed = (folders: LocalFolderView[], more: Partial<LocalFolderPage> = {}): LocalHelperFolders =>
  ({ kind: 'loaded', data: { state: 'ok', exposed: false, folders, omitted: 0, souls_unreadable: false, projects_unread: false, ...more } });
const PLACE = { where: 'computer' as const, chosen: true, folders: [A, C], main: A.key, touka_root: '/ws/before', seen: 's1' };
const mine: PlaceRead = { kind: 'mine', place: PLACE };
const inTouka = { kind: 'mine', place: { ...PLACE, where: 'touka', chosen: false, folders: [], main: null, touka_root: '/ws/games' } } satisfies PlaceRead;

const p = (key: string, options?: Record<string, unknown>) => i18n.t(`projects.place.${key}`, options);
const v = (key: string, options?: Record<string, unknown>) => i18n.t(`projects.projects_view.${key}`, options);
const press = (name: string) => act(async () => { fireEvent.click(screen.getByRole('button', { name })); });
const add = () => press(v('add_project_button'));
const edit = () => press(v('edit_project_aria', { name: 'Games' }));
const save = () => press(v('save_button'));
const box = (name: string) => screen.getByRole('checkbox', { name: new RegExp(`^${name}`) });
const radio = (name: string) => screen.getByRole('radio', { name: new RegExp(`^${name}`) });
const form = () => screen.getByLabelText(v('field_name_label')).closest<HTMLElement>('.mb-8')!;
const nameIt = (value: string) => fireEvent.change(screen.getByLabelText(v('field_name_label')), { target: { value } });
const wasAsked = () => asked.mock.calls.some(([enabled]) => enabled);
const show = () => act(async () => { render(<ProjectsView />); });

beforeEach(() => {
  vi.clearAllMocks();
  projects = [];
  role = 'admin';
  read = listed([open(A, { executable: true, writable: true }), open(B, { writable: true })]);
  saveProject.mockResolvedValue({ ok: true });
  fetchProjectPlace.mockResolvedValue(mine);
});

describe('新增專案', () => {
  it('管理員：選「我的電腦上」才問小幫手；第一個勾的是主要的，送出指紋，不送路徑', async () => {
    await show();
    await add();
    expect(radio(p('touka'))).toBeChecked();
    expect(wasAsked()).toBe(false);
    fireEvent.click(radio(p('computer')));
    expect(wasAsked()).toBe(true);
    expect(screen.queryByLabelText(v('field_root_path_label'))).not.toBeInTheDocument();
    expect(box('ComfyUI').closest('label')).toHaveTextContent(p('way.executable'));
    expect(box('models').closest('label')).toHaveTextContent(p('way.writable'));
    nameIt('Art');
    fireEvent.click(box('models'));
    expect(screen.queryByRole('group', { name: p('main_label') })).not.toBeInTheDocument(); // 只有一個，不用選
    fireEvent.click(box('ComfyUI'));
    expect(within(screen.getByRole('group', { name: p('main_label') })).getByLabelText('models')).toBeChecked();
    await save();
    expect(saveProject).toHaveBeenCalledWith({
      id: expect.stringMatching(/^proj-/), name: 'Art', description: '', root_path: '',
      place: { seen: null, to: 'computer', folders: [B.key, A.key], main: B.key },
    });
  });

  it('再按一次新增：表單還是選著「我的電腦上」，照樣問小幫手；關掉就不問', async () => {
    await show();
    await add();
    fireEvent.click(radio(p('computer')));
    await add();
    expect(box('ComfyUI')).toBeInTheDocument();
    expect(asked).toHaveBeenLastCalledWith(true);
    await press(v('cancel_button'));
    expect(asked).toHaveBeenLastCalledWith(false);
  });

  it.each([
    ['一個都沒開放', 0, 'projects.place.nothing_open'],
    ['有開放的沒列出來', 1, 'settings.local_helper_tab.folders_omitted'],
  ])('名單是空的，%s：說的不一樣', async (_name, omitted, said) => {
    read = listed([], { omitted });
    await show();
    await add();
    fireEvent.click(radio(p('computer')));
    const both = ['projects.place.nothing_open', 'settings.local_helper_tab.folders_omitted'].map((key) => i18n.t(key, { count: omitted }));
    expect(both.filter((text) => screen.queryByText(text))).toEqual([i18n.t(said, { count: omitted })]);
  });

  it('一般使用者：只有路徑，沒有選項，也不問小幫手', async () => {
    role = 'user';
    await show();
    await add();
    expect(screen.queryByRole('radio')).not.toBeInTheDocument();
    expect(screen.getByLabelText(v('field_root_path_label'))).toBeInTheDocument();
    expect(wasAsked()).toBe(false);
  });

  it('缺什麼就說，焦點移過去，不送；補了就不說了', async () => {
    await show();
    await add();
    await save();
    expect(screen.getByRole('alert')).toHaveTextContent(p('missing.name'));
    expect(screen.getByLabelText(v('field_name_label'))).toHaveFocus();
    nameIt('Art');
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    await save();
    expect(screen.getByRole('alert')).toHaveTextContent(p('missing.root'));
    expect(screen.getByLabelText(v('field_root_path_label'))).toHaveFocus();
    fireEvent.click(radio(p('computer')));
    await save();
    expect(screen.getByRole('alert')).toHaveTextContent(p('missing.folders'));
    expect(box('ComfyUI')).toHaveFocus();
    expect(saveProject).not.toHaveBeenCalled();
  });

  it('最多八個：到了就不能再勾，勾著的還能取消', async () => {
    const nine = Array.from({ length: 9 }, (_, i) => open({ key: String(i).repeat(64), name: `folder ${i}` }));
    read = listed(nine);
    await show();
    await add();
    fireEvent.click(radio(p('computer')));
    for (let i = 0; i < 8; i += 1) fireEvent.click(box(`folder ${i}`));
    expect(box('folder 8')).toBeDisabled();
    expect(screen.getByText(p('limit', { max: 8 }))).toBeInTheDocument();
    fireEvent.click(box('folder 0'));
    expect(box('folder 8')).toBeEnabled();
  });
});

describe('從表單新增工作區（ADR-0384）', () => {
  const NEW = { key: 'd'.repeat(64), name: 'Train' };
  const SENT: LocalWorkspaceProgress = { ticket: 't1', state: 'asking', code: null, id: NEW.key, name: NEW.name, adding: true, souls_saved: null };
  const base = [open(A, { executable: true, writable: true }), open(B, { writable: true })];
  const helper = (workspace: LocalWorkspaceProgress | null = null, folders = base) => listed(folders, { sets_workspaces: true, workspace });
  const ready = (more: Partial<LocalWorkspaceProgress> = {}, folders = base) => helper({ ...SENT, state: 'done', ...more }, [...folders, open(NEW)]);
  const word = (key: string) => i18n.t(`settings.local_helper_tab.workspace.${key}`);
  const said = (key: string) => screen.queryByText(p(`added.${key}`, { max: 8 }));

  let rerender: () => Promise<void>;
  /** 小幫手的名單換了一份。 */
  const now = async (next: LocalHelperFolders) => { read = next; await rerender(); };
  async function start(name = 'Art', project?: Project) {
    read = helper();
    projects = project ? [project] : [];
    let view: ReturnType<typeof render>;
    await act(async () => { view = render(<ProjectsView />); });
    rerender = () => act(async () => { view.rerender(<ProjectsView />); });
    await (project ? edit() : add());
    if (!project) fireEvent.click(radio(p('computer')));
    if (name && !project) nameIt(name);
  }
  async function send(answer: LocalWorkspaceProgress = SENT) {
    fetchTouka.mockResolvedValueOnce(new Response(JSON.stringify(answer)));
    await press(word('add'));
    fireEvent.change(screen.getByLabelText(i18n.t('settings.local_helper_tab.open_label')), { target: { value: 'x/Train' } });
    await press(word('submit'));
  }
  const wish = () => JSON.parse(fetchTouka.mock.calls.at(-1)![2].body as string);

  it('送出專案的名稱；等的時候請人別存別關，不說離開沒關係；做好了勾起來，按儲存才算', async () => {
    await start();
    await send();
    expect(wish()).toMatchObject({ path: 'x/Train', adding: true, project: 'Art' });
    expect(askedAgain).toHaveBeenLastCalledWith(1); // 馬上重讀
    expect(said('waiting')).toBeInTheDocument();
    expect(screen.queryByText(word('leave'))).toBeNull();
    await now(helper({ ...SENT, state: 'checking' }));
    expect(said('waiting')).toBeInTheDocument();
    await now(ready());
    expect(box('Train')).toBeChecked();
    expect(said('ticked')).toBeInTheDocument();
    expect(saveProject).not.toHaveBeenCalled();
    await save();
    expect(saveProject).toHaveBeenCalledWith(expect.objectContaining({
      place: { seen: null, to: 'computer', folders: [NEW.key], main: NEW.key },
    }));
  });

  it('專案的表單也能請小幫手建一個新的；做好了照樣勾一次（ADR-0398）', async () => {
    await start();
    await now(listed(base, { sets_workspaces: true, creates_folders: true, workspace: null }));
    fetchTouka.mockResolvedValueOnce(new Response(JSON.stringify(SENT)));
    await press(word('add'));
    fireEvent.change(screen.getByLabelText(word('parent_label')), { target: { value: 'D:\\' } });
    fireEvent.change(screen.getByLabelText(word('name_label')), { target: { value: 'Train' } });
    await press(word('submit'));
    expect(wish()).toMatchObject({ path: 'D:\\Train', create: true, executable: true, project: 'Art', start_lease: true });
    await now(ready());
    expect(box('Train')).toBeChecked();
    fireEvent.click(box('Train'));
    await now(ready());
    expect(box('Train')).not.toBeChecked();
  });

  it('還沒取名：說是正在新增的專案', async () => {
    await start('');
    await send();
    expect(wish().project).toBe(p('new_name'));
  });

  it('自己取消勾選：不會又勾回來，也不說已經勾了', async () => {
    await start();
    await send();
    await now(ready());
    fireEvent.click(box('Train'));
    await now(ready());
    expect(box('Train')).not.toBeChecked();
    expect([said('ticked'), said('not_ticked')].map(Boolean)).toEqual([false, true]);
  });

  it('滿了八個：不擠掉別的，說要自己勾', async () => {
    const eight = Array.from({ length: 8 }, (_, i) => open({ key: String(i).repeat(64), name: `folder ${i}` }));
    await start();
    await now(helper(null, eight));
    for (let i = 0; i < 8; i += 1) fireEvent.click(box(`folder ${i}`));
    await send();
    await now(ready({}, eight));
    expect(box('Train')).not.toBeChecked();
    expect(said('not_ticked')).toBeInTheDocument();
  });

  it.each([
    ['沒有開放', { ...SENT, state: 'not_done', code: 'no_decision' } as const, /上次送的「Train」沒有開放/, [false, false]],
    ['被別的分頁換掉', { ...SENT, ticket: 't2', name: 'Other' } as const, /不確定上次送的「Train」有沒有開好/, [false, true]],
  ])('%s：說出來，不勾', async (_name, progress, text, notes) => {
    await start();
    await send();
    await now(helper(progress));
    expect(screen.getByText(text)).toBeInTheDocument();
    expect([said('waiting'), said('not_ticked')].map(Boolean)).toEqual(notes);
  });

  it('別的分頁送的：不勾，也不在這張表單說', async () => {
    await start();
    await now(ready());
    expect(box('Train')).not.toBeChecked();
    expect(screen.queryByText(/Train」/)).toBeNull();
  });

  it('等的時候改去編輯別的專案：不會勾進那一個', async () => {
    await start();
    await send();
    projects = [MINE];
    await rerender();
    await edit();
    await now(ready());
    expect(box('Train')).not.toBeChecked();
    expect(said('ticked')).toBeNull();
  });

  it('正在儲存的時候做好了：先不勾（這次存的沒有它），存不成才勾', async () => {
    await start('', MINE);
    await send();
    let finish: (value: ProjectSaveResult) => void = () => {};
    saveProject.mockReturnValueOnce(new Promise((resolve) => { finish = resolve; }));
    await save();
    await now(ready());
    expect(box('Train')).not.toBeChecked();
    await act(async () => { finish({ ok: false }); });
    expect(box('Train')).toBeChecked();
  });

  it.each([[false], [undefined]])('小幫手還不收（%s）：沒有按鈕', async (sets_workspaces) => {
    await start();
    await now(listed(base, { sets_workspaces }));
    expect(screen.queryByRole('button', { name: word('add') }) !== null).toBe(sets_workspaces === undefined); // 離線：上次收就留著
  });
});

describe('編輯專案', () => {
  it('讀到位置之前不能存；讀不到可以再讀一次', async () => {
    projects = [BASE];
    let answer: (value: PlaceRead) => void = () => {};
    fetchProjectPlace.mockReturnValueOnce(new Promise((resolve) => { answer = resolve; }));
    await show();
    await edit();
    expect(screen.getByText(p('reading'))).toBeInTheDocument();
    expect(screen.getByRole('button', { name: v('save_button') })).toBeDisabled();
    await act(async () => answer({ kind: 'failed' }));
    expect(screen.getByText(p('reasons.place_unknown'))).toBeInTheDocument();
    fetchProjectPlace.mockResolvedValueOnce(inTouka);
    await press(p('read_again'));
    expect(screen.getByRole('button', { name: v('save_button') })).toBeEnabled();
    expect(screen.getByLabelText(v('field_root_path_label'))).toHaveValue('/ws/games');
  });

  it('不在了：說出來、重抓清單，只能關掉', async () => {
    projects = [BASE];
    fetchProjectPlace.mockResolvedValue({ kind: 'gone' });
    await show();
    refreshProjects.mockClear();
    await edit();
    expect(screen.getByText(p('gone'))).toBeInTheDocument();
    expect(refreshProjects).toHaveBeenCalledTimes(1);
    expect(screen.getByRole('button', { name: v('save_button') })).toBeDisabled();
  });

  it('沒開放的還在清單上；拿掉主要的不自動換，全部拿掉先提醒、也能存', async () => {
    projects = [MINE];
    await show();
    await edit();
    expect(box('old one').closest('label')).toHaveTextContent(p('way.closed'));
    fireEvent.click(box('ComfyUI'));
    expect(screen.getByText(p('main_none'))).toBeInTheDocument();
    expect(screen.getByText(p('notice.stops'))).toBeInTheDocument();
    fireEvent.click(box('old one'));
    expect(box('old one')).toBeInTheDocument(); // 存之前還能勾回來
    expect(screen.getByText(p('notice.none_left'))).toBeInTheDocument();
    await save();
    expect(saveProject.mock.calls[0][0].place).toEqual({ seen: 's1', to: 'computer', folders: [], main: null });
  });

  it('主要的資料夾也用現在的名稱', async () => {
    projects = [MINE];
    read = listed([open({ ...A, name: C.name }), open({ ...C, name: A.name })]); // 兩個互換了名稱
    await show();
    await edit();
    expect(within(screen.getByRole('group', { name: p('main_label') })).getByLabelText(C.name)).toBeChecked();
  });

  it('清單還說在 Touka 裡、其實已經在電腦上：照讀到的顯示，也問小幫手', async () => {
    projects = [BASE];
    await show();
    await edit();
    expect(box('ComfyUI').closest('label')).toHaveTextContent(p('way.executable'));
    expect(asked).toHaveBeenLastCalledWith(true);
  });

  it('改回 Touka 裡：路徑先填原本的位置，說會停', async () => {
    projects = [MINE];
    await show();
    await edit();
    fireEvent.click(radio(p('touka')));
    expect(screen.getByLabelText(v('field_root_path_label'))).toHaveValue('/ws/before');
    expect(screen.getByText(p('notice.to_touka'))).toBeInTheDocument();
    expect(screen.getByText(p('notice.stops'))).toBeInTheDocument();
    await save();
    expect(saveProject.mock.calls[0][0]).toMatchObject({ root_path: '/ws/before', place: { seen: 's1', to: 'touka' } });
  });

  it('被降級的主人：看得到自己選的、可以拿掉；不問小幫手，也說為什麼沒有狀態', async () => {
    role = 'user';
    projects = [MINE];
    await show();
    await edit();
    expect(box('ComfyUI')).toBeChecked();
    expect(screen.queryByRole('checkbox', { name: /^models/ })).not.toBeInTheDocument();
    expect(screen.getAllByText(p('helper.not_admin')).length).toBeGreaterThan(0);
    expect(wasAsked()).toBe(false);
  });

  it.each([['theirs'], ['nobodys']] as const)('不是自己的（%s）：不能放到電腦上，說為什麼；不說要放哪裡', async (kind) => {
    projects = [BASE];
    fetchProjectPlace.mockResolvedValue({ kind });
    await show();
    await edit();
    expect(radio(p('computer'))).toBeDisabled();
    expect(screen.getByText(p(`reasons.${kind === 'theirs' ? 'not_your_project' : 'project_has_no_owner'}`))).toBeInTheDocument();
    nameIt('New');
    await save();
    expect(saveProject).toHaveBeenCalledWith({ id: 'p1', name: 'New', description: '', root_path: '/ws/games' });
  });

  it('別人電腦上的：只能改名稱和說明', async () => {
    projects = [{ ...MINE, owned_by: 'someone_else', computer_folders: undefined }];
    fetchProjectPlace.mockResolvedValue({ kind: 'theirs' });
    await show();
    await edit();
    expect(screen.getByText(p('reasons.not_your_project'))).toBeInTheDocument();
    expect(screen.queryByRole('radio')).not.toBeInTheDocument();
    await save();
    expect(saveProject).toHaveBeenCalledWith({ id: 'p1', name: 'Games', description: '', root_path: '' });
  });

  it.each<[string, ProjectSaveResult, string]>([
    ['剛剛被改過', { ok: false, code: 'PROJECT_PLACE_CHANGED' }, 'codes.PROJECT_PLACE_CHANGED'],
    ['要重新選資料夾', { ok: false, code: 'VALIDATION_ERROR', reason: 'folder_required' }, 'reasons.folder_required'],
  ])('%s：重抓清單和位置，打好的名稱留著，不自己重送', async (_name, refused, why) => {
    projects = [MINE];
    await show();
    await edit();
    nameIt('New name');
    fireEvent.click(box('ComfyUI'));
    saveProject.mockResolvedValueOnce(refused);
    fetchProjectPlace.mockResolvedValueOnce({ kind: 'mine', place: { ...PLACE, folders: [B], main: B.key, seen: 's2' } });
    refreshProjects.mockClear();
    await save();
    expect(toast.error).toHaveBeenCalledWith(p(why));
    expect(refreshProjects).toHaveBeenCalledTimes(1);
    expect(screen.getByLabelText(v('field_name_label'))).toHaveValue('New name');
    expect(box('models')).toBeChecked();
    expect(box('ComfyUI')).not.toBeChecked();
    expect(saveProject).toHaveBeenCalledTimes(1);
    await save();
    expect(saveProject.mock.calls[1][0]).toMatchObject({ name: 'New name', place: { seen: 's2', folders: [B.key] } });
  });
});

describe('改到電腦上之前', () => {
  const choose = async (leaving: LeavingTouka, others: Project[] = []) => {
    projects = [{ ...BASE, root_path: '/ws/older' }, ...others]; // 清單是舊的：照讀到的說
    fetchProjectPlace.mockResolvedValue({ kind: 'mine', place: { ...inTouka.place, leaving } });
    await show();
    await edit();
    fireEvent.click(radio(p('computer')));
  };
  const downloadHere = () => screen.queryByRole('button', { name: v('download_button') });

  it('能下載的：當場就能先下載，表單不關；打包時不能再按', async () => {
    await choose({ no_download: null, avatar_of: [] });
    expect(screen.getByText(p('notice.to_computer'))).toBeInTheDocument();
    expect(screen.getByText(p('notice.download_first'))).toBeInTheDocument();
    await press(v('download_button'));
    expect(confirmToast.mock.calls[0][0]).toBe(v('download_confirm_message'));
    let done: (value: { ok: boolean }) => void = () => {};
    downloadProject.mockReturnValueOnce(new Promise((resolve) => { done = resolve; }));
    await act(async () => { void confirmToast.mock.calls[0][1](); });
    expect(downloadProject).toHaveBeenCalledWith(projects[0]);
    expect(within(form()).getByRole('button', { name: v('download_in_progress') })).toBeDisabled();
    await act(async () => done({ ok: true }));
    expect(downloadHere()).toBeEnabled();
    expect(radio(p('computer'))).toBeChecked();
  });

  it('不能下載的：說為什麼、要自己從哪裡複製，沒有按鈕', async () => {
    await choose({ no_download: { code: 'VALIDATION_ERROR', reason: 'not_dedicated_space' }, avatar_of: [] });
    expect(screen.getByText(p('notice.cannot_download', { why: v('download_reasons.not_dedicated_space') }))).toBeInTheDocument();
    expect(screen.getByText(p('notice.copy_yourself', { root: '/ws/games' }))).toBeInTheDocument();
    expect(downloadHere()).not.toBeInTheDocument();
  });

  it('正在打包別的專案：不能按，但不說成這個在打包', async () => {
    await choose({ no_download: null, avatar_of: [] }, [{ ...BASE, id: 'p2', name: 'Other' }]);
    downloadProject.mockReturnValueOnce(new Promise(() => {}));
    await press(v('download_aria', { name: 'Other' }));
    await act(async () => { void confirmToast.mock.calls[0][1](); });
    expect(within(form()).getByRole('button', { name: v('download_button') })).toBeDisabled();
  });

  it('有靈魂的形象放在裡面：說是誰的；選回 Touka 裡就都不提', async () => {
    await choose({ no_download: null, avatar_of: ['Fay', 'Mio'] });
    expect(screen.getByText(p('notice.avatar', { souls: 'Fay, Mio' }))).toBeInTheDocument();
    fireEvent.click(radio(p('touka')));
    expect(screen.queryByText(p('notice.avatar', { souls: 'Fay, Mio' }))).not.toBeInTheDocument();
    expect(downloadHere()).not.toBeInTheDocument();
  });
});

describe('到設定的「本機小幫手」', () => {
  const links = () => screen.queryAllByRole('link', { name: p('open_settings') });
  const leadsThere = (link: HTMLElement) => {
    const to = new URL(link.getAttribute('href')!, 'http://touka/').searchParams;
    expect([to.get('view'), to.get('tab')]).toEqual(['settings', 'local_helper']);
    expect(link).toHaveAttribute('target', '_blank'); // 表單填到一半的還在
  };

  it('表單選了電腦就有；選 Touka 裡沒有', async () => {
    await show();
    await add();
    expect(links()).toEqual([]);
    fireEvent.click(radio(p('computer')));
    expect(links()).toHaveLength(1);
    leadsThere(links()[0]);
  });

  it('小幫手有問題時，那句話旁邊就有；沒問題時不放', async () => {
    projects = [MINE];
    read = { kind: 'failed', code: 'LOCAL_HELPER_NOT_PAIRED' };
    await show();
    expect(links()).toHaveLength(1);
    leadsThere(links()[0]);
  });

  it('卡片都正常時沒有', async () => {
    projects = [MINE];
    await show();
    expect(links()).toEqual([]);
  });

  it('程式還沒停：請他到設定看的時候有', async () => {
    projects = [BASE];
    fetchProjectPlace.mockResolvedValue(inTouka);
    saveProject.mockResolvedValueOnce({ ok: true, left: { still_stopping: 1, unseen: false } });
    await show();
    await edit();
    await save();
    expect(links()).toHaveLength(1);
  });

  it('不是管理員：沒有那一頁，不放', async () => {
    role = 'user';
    projects = [MINE];
    saveProject.mockResolvedValueOnce({ ok: true, left: { still_stopping: 1, unseen: false } });
    await show();
    await edit();
    expect(screen.getAllByText(p('helper.not_admin')).length).toBeGreaterThan(0);
    await save();
    expect(links()).toEqual([]);
  });

  it('別人的專案，程式在他的電腦上：這裡的設定看不到，不放', async () => {
    projects = [{ ...MINE, owned_by: 'someone_else', computer_folders: undefined }];
    deleteProject.mockResolvedValueOnce({ ok: true, left: { still_stopping: 1, unseen: false } });
    await show();
    await press(v('delete_project_aria', { name: 'Games' }));
    await act(async () => { await confirmToast.mock.calls[0][1](); });
    expect(links()).toEqual([]);
  });
});

describe('專案卡片', () => {
  it('自己的：寫資料夾和現在能做什麼，沒有下載', async () => {
    projects = [MINE];
    await show();
    const list = screen.getByRole('list', { name: p('computer') });
    expect(within(list).getAllByRole('listitem').map((one) => one.textContent)).toEqual([
      `ComfyUI${p('way.executable')}`, `old one${p('way.closed')}`,
    ]);
    expect(screen.queryByRole('button', { name: v('download_aria', { name: 'Games' }) })).not.toBeInTheDocument();
    await press(v('open_session_button'));
    expect(handleNewSession).toHaveBeenCalledWith('p1');
  });

  it.each<[string, Partial<Project>, string, string | null]>([
    ['別人的', { owned_by: 'someone_else', computer_folders: undefined }, 'card.theirs', 'no_chat.theirs'],
    ['沒有主人的', { owned_by: 'nobody', computer_folders: undefined }, 'card.nobodys', 'no_chat.nobodys'],
    ['讀不到選了哪些', { computer_folders: undefined }, 'card.unread', null],
    ['還沒選', { computer_folders: [] }, 'card.none', null],
  ])('%s：說出來；用不了的不能開對話', async (_name, more, said, blocked) => {
    projects = [{ ...MINE, ...more }];
    await show();
    expect(screen.getByText(p(said))).toBeInTheDocument();
    const start = screen.getByRole('button', { name: v('open_session_button') });
    if (blocked) {
      expect(start).toBeDisabled();
      expect(screen.getByText(p(blocked))).toBeInTheDocument();
    } else expect(start).toBeEnabled();
  });

  it.each<[string, LocalHelperFolders, string]>([
    ['沒有配對', { kind: 'failed', code: 'LOCAL_HELPER_NOT_PAIRED' }, 'projects.place.helper.not_paired'],
    ['配對的是別人', { kind: 'denied' }, 'projects.place.codes.LOCAL_HELPER_NOT_PAIRED_HUMAN'],
    ['讀不到', { kind: 'failed' }, 'settings.local_helper_tab.folders_failed'],
    ['停止服務中', listed([open(A)], { exposed: true }), 'settings.local_helper_tab.folders_exposed'],
    ['沒連上', listed([], { state: 'offline' }), 'settings.local_helper_tab.folders_offline'],
    ['等回報', listed([], { state: 'waiting' }), 'settings.local_helper_tab.folders_waiting'],
    ['太久沒回報', listed([], { state: 'stale' }), 'settings.local_helper_tab.folders_stale'],
  ])('小幫手%s：說一次，資料夾只寫名稱，不說成沒開放', async (_name, state, said) => {
    projects = [MINE, { ...MINE, id: 'p2', name: 'Two' }];
    read = state;
    await show();
    expect(screen.getAllByText(i18n.t(said))).toHaveLength(1);
    expect(screen.getAllByRole('listitem').map((one) => one.textContent)).toEqual(['ComfyUI', 'old one', 'ComfyUI', 'old one']);
  });

  it('名單沒列完：找不到的不說成沒開放；暫停中的說暫停；名稱用現在的', async () => {
    projects = [MINE];
    read = listed([open({ ...A, name: 'Renamed' }, { usable: false })], { omitted: 2 });
    await show();
    expect(screen.getAllByRole('listitem').map((one) => one.textContent)).toEqual([`Renamed${p('way.paused')}`, 'old one']);
  });

  it('沒有自己的電腦專案：不問小幫手', async () => {
    projects = [BASE, { ...MINE, id: 'p2', owned_by: 'someone_else', computer_folders: undefined }];
    await show();
    expect(wasAsked()).toBe(false);
  });
});

describe('存好或刪除之後，程式還沒停', () => {
  const said = (how: string, where: string, n = 0) => `${p(`left.${how}`, { n, name: 'Games' })}${p(`left.${where}`)}`;

  it.each<[string, { still_stopping: number; unseen: boolean }, string, string]>([
    ['還有兩個', { still_stopping: 2, unseen: false }, 'admin', said('still', 'admin', 2)],
    ['看不到', { still_stopping: 0, unseen: true }, 'admin', said('unseen', 'admin')],
    ['不是管理員，到小幫手看', { still_stopping: 1, unseen: true }, 'user', said('still', 'other', 1)],
  ])('存好：%s', async (_name, left, who, text) => {
    role = who;
    projects = [MINE];
    saveProject.mockResolvedValueOnce({ ok: true, left });
    await show();
    await edit();
    fireEvent.click(box('ComfyUI'));
    await save();
    expect(screen.getByText(text).closest('[role="status"]')).toBeInTheDocument();
    saveProject.mockResolvedValueOnce({ ok: true, left: { still_stopping: 0, unseen: false } });
    await edit();
    await save();
    expect(screen.getByText(text)).toBeInTheDocument(); // 這次沒有要停的，不代表上次的停好了
  });

  it.each<[string, Partial<Project>, string]>([
    ['自己的', {}, 'admin'],
    ['別人的：那份清單只有他看得到，請他去看', { owned_by: 'someone_else', computer_folders: undefined }, 'owner'],
  ])('刪除%s：先說電腦上的檔案不會刪、程式會停；刪完還沒停的說出來', async (_name, more, where) => {
    projects = [{ ...MINE, ...more }];
    deleteProject.mockResolvedValueOnce({ ok: true, left: { still_stopping: 1, unseen: false } });
    await show();
    await press(v('delete_project_aria', { name: 'Games' }));
    expect(confirmToast.mock.calls[0][0]).toBe(p('delete_confirm'));
    await act(async () => { await confirmToast.mock.calls[0][1](); });
    expect(screen.getByText(said('still', where, 1))).toBeInTheDocument();
  });

  it('刪不掉：說原因', async () => {
    projects = [MINE];
    deleteProject.mockResolvedValueOnce({ ok: false, code: 'SYSTEM_ERROR', reason: 'place_unknown' });
    await show();
    await press(v('delete_project_aria', { name: 'Games' }));
    await act(async () => { await confirmToast.mock.calls[0][1](); });
    expect(toast.error).toHaveBeenCalledWith(p('reasons.place_unknown'));
  });
});
