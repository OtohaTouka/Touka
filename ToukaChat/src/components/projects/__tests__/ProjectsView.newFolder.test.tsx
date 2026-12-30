/**
 * 專案頁「建一個新資料夾」（ADR-0397）：能建時預設就是它，填名稱、按一個鈕；不能建時照舊填路徑，並說為什麼。
 * 編輯專案不受影響；被拒絕時表單留著，說得出原因。
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { toast } from 'sonner';
import i18n from '@/lib/i18n';
import { ProjectsView } from '../ProjectsView';

const saveProject = vi.fn();
const createProjectInNewFolder = vi.fn();
const refreshProjects = vi.fn();
const fetchProjectSpace = vi.fn();
const SPACE = '/app/workspace/touka-projects';
const PROJECT = { id: 'proj-7', name: 'GameDev', root_path: `${SPACE}/game`, description: '', updatedAt: 0 };
const fetchProjectPlace = vi.fn(async () => ({
  kind: 'mine', place: { where: 'touka', chosen: false, folders: [], main: null, seen: 's', touka_root: PROJECT.root_path },
}));
let role = 'user';

vi.mock('sonner', () => ({ toast: { error: vi.fn(), success: vi.fn() } }));
vi.mock('@/contexts/AuthContext', () => ({ useAuth: () => ({ user: { role } }) }));
vi.mock('@/hooks/settings/useLocalHelperFolders', () => ({ useLocalHelperFolders: () => ({ kind: 'loading' }) }));
vi.mock('@/lib/providers/ChatProvider', () => ({ useChat: () => ({ handleNewSession: vi.fn() }) }));
vi.mock('@/lib/providers/ModelProvider', () => ({ useModels: () => ({ availableModels: [] }) }));
vi.mock('@/hooks/useConfirmToast', () => ({ useConfirmToast: () => ({ confirmToast: vi.fn() }) }));
vi.mock('@/lib/providers/SessionListProvider', () => ({ useSessionList: () => ({ refreshSessions: vi.fn() }) }));
vi.mock('@/lib/providers/ProjectProvider', () => ({
  useProjects: () => ({ projects: [PROJECT], isLoading: false, refreshProjects }),
}));
vi.mock('@/hooks/useProjects', () => ({
  useProjects: () => ({
    saveProject, createProjectInNewFolder, fetchProjectSpace, fetchProjectPlace, deleteProject: vi.fn(), downloadProject: vi.fn(),
  }),
}));

const view = (key: string, options?: Record<string, unknown>) => i18n.t(`projects.projects_view.${key}`, options);
const words = (key: string, options?: Record<string, unknown>) => i18n.t(`projects.new_folder.${key}`, options);
const name = () => screen.getByLabelText(view('field_name_label'));
const folder = () => screen.getByLabelText(words('name_label'));
const path = () => screen.queryByLabelText(view('field_root_path_label'));
const choice = (key: string) => screen.queryByRole('radio', { name: words(key) });
const type = (field: HTMLElement | null, value: string) => fireEvent.change(field!, { target: { value } });
const save = () => fireEvent.click(screen.getByRole('button', { name: view('save_button') }));
const available = (reason: string | null = null) => ({ space: SPACE, newFolder: { available: reason === null, reason } });

async function openNew() {
  render(<ProjectsView />);
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: view('add_project_button') })); });
  refreshProjects.mockClear();
}

describe('ProjectsView 建一個新資料夾', () => {
  beforeEach(() => {
    role = 'user';
    for (const mock of [saveProject, createProjectInNewFolder, refreshProjects]) mock.mockReset();
    fetchProjectSpace.mockReset().mockResolvedValue(available());
    vi.mocked(toast.error).mockReset();
  });

  it('預設就是建新的：英文名稱連資料夾都填好，按儲存就建，成功後收起表單並重抓清單', async () => {
    createProjectInNewFolder.mockResolvedValueOnce({ ok: true });
    await openNew();
    expect(choice('make')).toBeChecked();
    expect(path()).not.toBeInTheDocument();
    expect(folder()).toHaveAccessibleDescription(words('help', { space: SPACE }));
    type(name(), 'My Game: 2');
    expect(folder()).toHaveValue('My-Game-2');
    save();
    await waitFor(() => expect(refreshProjects).toHaveBeenCalledTimes(1));
    expect(createProjectInNewFolder).toHaveBeenCalledWith({ name: 'My Game: 2', description: '', folder: 'My-Game-2' });
    expect(saveProject).not.toHaveBeenCalled();
    expect(screen.queryByText(view('create_form_title'))).not.toBeInTheDocument();
  });

  it('說明也送出去；資料夾名稱清空了就是空的，不再填回專案名稱', async () => {
    createProjectInNewFolder.mockResolvedValueOnce({ ok: true });
    await openNew();
    type(name(), 'repo');
    type(screen.getByLabelText(view('field_description_label')), '小遊戲');
    type(folder(), '');
    expect(folder()).toHaveValue('');
    type(folder(), 'repo-2');
    save();
    await waitFor(() => expect(createProjectInNewFolder).toHaveBeenCalledWith({ name: 'repo', description: '小遊戲', folder: 'repo-2' }));
  });

  it('中文名稱不猜：要自己填，沒填就說並把焦點移過去；改過的不再跟著名稱變', async () => {
    await openNew();
    type(name(), '我的遊戲');
    expect(folder()).toHaveValue('');
    save();
    expect(screen.getByRole('alert')).toHaveTextContent(i18n.t('projects.place.missing.folder'));
    expect(folder()).toHaveFocus();
    expect(createProjectInNewFolder).not.toHaveBeenCalled();
    type(folder(), ' my-game ');
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    type(name(), 'Other');
    expect(folder()).toHaveValue(' my-game ');
    createProjectInNewFolder.mockResolvedValueOnce({ ok: true });
    save();
    await waitFor(() => expect(createProjectInNewFolder).toHaveBeenCalledWith({ name: 'Other', description: '', folder: 'my-game' }));
  });

  it('改選現成的資料夾：照舊填路徑、走原本的登記', async () => {
    saveProject.mockResolvedValueOnce({ ok: true });
    await openNew();
    save();
    expect(screen.getByRole('alert')).toBeInTheDocument();
    fireEvent.click(choice('existing')!);
    expect(screen.queryByRole('alert')).not.toBeInTheDocument(); // 換了選項，剛才缺什麼就不算
    expect(screen.queryByLabelText(words('name_label'))).not.toBeInTheDocument();
    expect(screen.getByText(view('project_space_hint', { space: SPACE }))).toBeInTheDocument();
    type(name(), 'repo');
    save();
    expect(screen.getByRole('alert')).toHaveTextContent(i18n.t('projects.place.missing.root'));
    type(path(), `${SPACE}/repo`);
    save();
    await waitFor(() => expect(saveProject).toHaveBeenCalledWith(expect.objectContaining({ name: 'repo', root_path: `${SPACE}/repo` })));
    expect(createProjectInNewFolder).not.toHaveBeenCalled();
  });

  it('回應來之前已經在打路徑：維持現成的，不把字收掉', async () => {
    let answer: (value: unknown) => void = () => {};
    fetchProjectSpace.mockReturnValue(new Promise(resolve => { answer = resolve; }));
    await openNew();
    type(path(), '/app/w');
    await act(async () => { answer(available()); });
    expect(choice('existing')).toBeChecked();
    expect(path()).toHaveValue('/app/w');
  });

  it.each(['switched_off', 'no_space', 'space_not_writable'])('不能建（%s）：照舊填路徑，說為什麼', async (reason) => {
    fetchProjectSpace.mockResolvedValue(available(reason));
    await openNew();
    expect(choice('make')).not.toBeInTheDocument();
    expect(path()).toHaveAccessibleDescription(expect.stringContaining(words(`reasons.${reason}`)));
  });

  it.each([['舊後端沒有這一欄', { space: SPACE, newFolder: null }], ['讀不到', null]])('%s：和以前一樣', async (_name, answer) => {
    fetchProjectSpace.mockResolvedValue(answer);
    await openNew();
    expect(screen.queryAllByRole('radio')).toHaveLength(0);
    expect(path()).toBeInTheDocument();
  });

  it('編輯專案：照舊只有路徑，不說能不能建', async () => {
    fetchProjectSpace.mockResolvedValue(available('switched_off'));
    render(<ProjectsView />);
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: view('edit_project_aria', { name: PROJECT.name }) })); });
    expect(path()).toHaveValue(PROJECT.root_path);
    expect(screen.queryByText(words('reasons.switched_off'))).not.toBeInTheDocument();
    expect(choice('make')).not.toBeInTheDocument();
  });

  it('管理員改選「我的電腦上」：建新資料夾那兩樣就不見了', async () => {
    role = 'admin';
    await openNew();
    expect(choice('make')).toBeChecked();
    fireEvent.click(screen.getByRole('radio', { name: i18n.t('projects.place.computer') }));
    expect(choice('make')).not.toBeInTheDocument();
    expect(screen.queryByLabelText(words('name_label'))).not.toBeInTheDocument();
  });

  it.each([
    ['已經有了（上一次逾時、其實建好了）', { code: 'PROJECT_FOLDER_EXISTS' }, 'error.project.folder_exists'],
    ['名稱還登記著', { code: 'PROJECT_FOLDER_TAKEN' }, 'projects.new_folder.taken'],
    ['伺服器出錯', { code: 'SYSTEM_ERROR' }, 'projects.projects_view.new_folder_failed'],
    ['斷線', {}, 'projects.projects_view.new_folder_failed'],
  ])('沒建成（%s）：說原因、填的字留著，也重抓清單：叫人先看清單，清單要是新的', async (_name, failure, key) => {
    createProjectInNewFolder.mockResolvedValueOnce({ ok: false, ...failure });
    await openNew();
    type(name(), 'repo');
    save();
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith(i18n.t(key)));
    expect(folder()).toHaveValue('repo');
    expect(refreshProjects).toHaveBeenCalledTimes(1);
  });

  it('登記現成的資料夾被拒絕：照舊不重抓', async () => {
    saveProject.mockResolvedValueOnce({ ok: false, code: 'PROJECT_FOLDER_TAKEN' });
    await openNew();
    fireEvent.click(choice('existing')!);
    type(name(), 'repo');
    type(path(), `${SPACE}/repo`);
    save();
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith(i18n.t('error.project.folder_taken')));
    expect(refreshProjects).not.toHaveBeenCalled();
  });
});
