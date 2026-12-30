/**
 * 專案頁的清單與聊天共用（彩排第 1 點）、編輯專案（第 7 點）、路徑範例照這個部署寫（第 8 點）。
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { toast } from 'sonner';
import i18n from '@/lib/i18n';
import { ProjectsView } from '../ProjectsView';

const saveProject = vi.fn();
const deleteProject = vi.fn();
const refreshProjects = vi.fn();
const refreshSessions = vi.fn();
const confirmToast = vi.fn();
const fetchProjectSpace = vi.fn();
const fetchProjectPlace = vi.fn();
const SEEN = { seen: 'seen-1', to: 'touka' };
const PROJECT = { id: 'proj-7', name: 'GameDev', root_path: 'D:/GameDev', description: '遊戲', updatedAt: 0 };
const OTHER = { id: 'proj-8', name: 'Other', root_path: 'D:/Other', description: '', updatedAt: 0 };

let projects = [PROJECT, OTHER];

vi.mock('sonner', () => ({ toast: { error: vi.fn(), success: vi.fn() } }));
vi.mock('@/contexts/AuthContext', () => ({ useAuth: () => ({ user: { role: 'user' } }) }));
vi.mock('@/hooks/settings/useLocalHelperFolders', () => ({ useLocalHelperFolders: () => ({ kind: 'loading' }) }));
vi.mock('@/lib/providers/ChatProvider', () => ({ useChat: () => ({ handleNewSession: vi.fn() }) }));
vi.mock('@/lib/providers/ModelProvider', () => ({ useModels: () => ({ availableModels: [] }) }));
vi.mock('@/hooks/useConfirmToast', () => ({ useConfirmToast: () => ({ confirmToast }) }));
vi.mock('@/lib/providers/SessionListProvider', () => ({ useSessionList: () => ({ refreshSessions }) }));
vi.mock('@/lib/providers/ProjectProvider', () => ({
  useProjects: () => ({ projects, isLoading: false, refreshProjects }),
}));
vi.mock('@/hooks/useProjects', () => ({
  useProjects: () => ({ saveProject, deleteProject, downloadProject: vi.fn(), fetchProjectSpace, fetchProjectPlace }),
}));

const t = (key: string, options?: Record<string, unknown>) => i18n.t(`projects.projects_view.${key}`, options);
const field = (key: string) => screen.getByLabelText(t(`${key}_label`));
/** 打開編輯，等讀到資料夾在哪裡（ADR-0378）；打開時重抓的那一次清單不算在後面 */
const openEdit = async (project = PROJECT) => {
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: t('edit_project_aria', { name: project.name }) })); });
  refreshProjects.mockClear();
};
const save = () => fireEvent.click(screen.getByRole('button', { name: t('save_button') }));

async function show() {
  render(<ProjectsView />);
  await waitFor(() => expect(refreshProjects).toHaveBeenCalledTimes(1)); // 進頁面時重抓一次
  refreshProjects.mockClear();
}

describe('ProjectsView', () => {
  beforeEach(() => {
    for (const mock of [saveProject, deleteProject, refreshProjects, refreshSessions, confirmToast]) mock.mockReset();
    projects = [PROJECT, OTHER];
    fetchProjectSpace.mockReset().mockResolvedValue(null);
    fetchProjectPlace.mockReset().mockImplementation(async (id: string) => ({
      kind: 'mine',
      place: { where: 'touka', chosen: false, folders: [], main: null, seen: 'seen-1', touka_root: (id === OTHER.id ? OTHER : PROJECT).root_path },
    }));
    vi.mocked(toast.error).mockReset();
  });

  it('編輯：先填好原本的內容，存的是同一個編號，成功後重抓共用的清單', async () => {
    saveProject.mockResolvedValueOnce({ ok: true });
    await show();
    await openEdit();
    expect(screen.getByText(t('edit_form_title'))).toBeInTheDocument();
    expect(field('field_name')).toHaveValue('GameDev');
    expect(field('field_root_path')).toHaveValue('D:/GameDev');
    expect(field('field_description')).toHaveValue('遊戲');
    fireEvent.change(field('field_name'), { target: { value: '落磚' } });
    save();
    await waitFor(() => expect(refreshProjects).toHaveBeenCalledTimes(1));
    expect(saveProject).toHaveBeenCalledWith({
      id: 'proj-7', name: '落磚', root_path: 'D:/GameDev', description: '遊戲', place: SEEN,
    });
    expect(screen.queryByText(t('edit_form_title'))).not.toBeInTheDocument();
  });

  it('別的分頁改過名稱和說明：沒動過的跟著新的，存檔不會寫回舊的', async () => {
    saveProject.mockResolvedValueOnce({ ok: true });
    const { rerender } = render(<ProjectsView />);
    refreshProjects.mockImplementation(async () => { projects = [{ ...PROJECT, name: '新名字', description: '新說明' }, OTHER]; });
    await openEdit();
    rerender(<ProjectsView />);
    expect(field('field_name')).toHaveValue('新名字');
    fireEvent.change(field('field_description'), { target: { value: '自己打的' } });
    save();
    await waitFor(() => expect(saveProject).toHaveBeenCalledWith(expect.objectContaining({ name: '新名字', description: '自己打的' })));
  });

  it('換資料夾才提醒後果；只改名字不提醒，新增也不提醒', async () => {
    await show();
    await openEdit();
    const notice = i18n.t('projects.place.notice.moved');
    fireEvent.change(field('field_name'), { target: { value: '落磚' } });
    expect(screen.queryByText(notice)).not.toBeInTheDocument();
    fireEvent.change(field('field_root_path'), { target: { value: 'D:/Moved' } });
    expect(screen.getByText(notice)).toBeInTheDocument();
    expect(field('field_root_path')).toHaveAccessibleDescription(expect.stringContaining(notice)); // 報讀器也知道有後果
    expect(screen.getByText(notice).parentElement).toHaveAttribute('aria-live', 'polite');
    fireEvent.click(screen.getByRole('button', { name: t('add_project_button') }));
    expect(field('field_root_path')).toHaveValue('');
    fireEvent.change(field('field_root_path'), { target: { value: 'D:/New' } });
    expect(screen.queryByText(notice)).not.toBeInTheDocument();
  });

  it('按編輯或新增：焦點移到名稱欄（表單在清單上方，不移就看不到）；再按同一個也回去，改到一半的不清掉', async () => {
    await show();
    await openEdit();
    expect(field('field_name')).toHaveFocus();
    fireEvent.change(field('field_name'), { target: { value: '改到一半' } });
    field('field_description').focus();
    await openEdit();
    expect(field('field_name')).toHaveFocus();
    expect(field('field_name')).toHaveValue('改到一半');
    fireEvent.click(screen.getByRole('button', { name: t('add_project_button') }));
    expect(field('field_name')).toHaveFocus();
  });

  it('編輯中改按另一個專案的編輯：換成那一個的內容', async () => {
    await show();
    await openEdit();
    await openEdit(OTHER);
    expect(field('field_name')).toHaveValue('Other');
  });

  it('新增：用新的編號', async () => {
    saveProject.mockResolvedValueOnce({ ok: true });
    await show();
    fireEvent.click(screen.getByRole('button', { name: t('add_project_button') }));
    fireEvent.change(field('field_name'), { target: { value: 'N' } });
    fireEvent.change(field('field_root_path'), { target: { value: 'D:/N' } });
    save();
    await waitFor(() => expect(refreshProjects).toHaveBeenCalledTimes(1));
    expect(saveProject.mock.calls[0][0].id).toMatch(/^proj-\d+$/);
    expect([PROJECT.id, OTHER.id]).not.toContain(saveProject.mock.calls[0][0].id);
  });

  it('存不了：說原因，表單留著改過的內容，不重抓', async () => {
    saveProject.mockResolvedValueOnce({ ok: false, code: 'VALIDATION_ERROR', reason: 'project_linked' });
    await show();
    await openEdit();
    fireEvent.change(field('field_name'), { target: { value: '落磚' } });
    save();
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith(t('space_reasons.project_linked')));
    expect(field('field_name')).toHaveValue('落磚');
    expect(refreshProjects).not.toHaveBeenCalled();
  });

  it('存的時候不能再按一次；改開別的表單，存完不會把那一個關掉', async () => {
    let finish: (value: { ok: boolean }) => void = () => {};
    saveProject.mockReturnValueOnce(new Promise((resolve) => { finish = resolve; }));
    await show();
    await openEdit();
    save();
    expect(screen.getByRole('button', { name: t('save_button') })).toBeDisabled();
    expect(screen.getByRole('button', { name: t('cancel_button') })).toBeDisabled();
    await openEdit(OTHER);
    await act(async () => finish({ ok: true }));
    expect(refreshProjects).toHaveBeenCalledTimes(1);
    expect(saveProject).toHaveBeenCalledTimes(1);
    expect(field('field_name')).toHaveValue('Other');
    expect(screen.getByRole('button', { name: t('save_button') })).toBeEnabled();
  });

  it('新增存到一半又開了一張新增：第一張存完，第二張和它的內容還在', async () => {
    let finish: (value: { ok: boolean }) => void = () => {};
    saveProject.mockReturnValueOnce(new Promise((resolve) => { finish = resolve; }));
    await show();
    const add = () => fireEvent.click(screen.getByRole('button', { name: t('add_project_button') }));
    add();
    fireEvent.change(field('field_name'), { target: { value: '第一張' } });
    fireEvent.change(field('field_root_path'), { target: { value: 'D:/One' } });
    save();
    await openEdit(OTHER);
    add();
    fireEvent.change(field('field_name'), { target: { value: '第二張' } });
    await act(async () => finish({ ok: true }));
    expect(refreshProjects).toHaveBeenCalledTimes(1);
    expect(field('field_name')).toHaveValue('第二張');
  });

  it('存的時候繞去別張又回到同一個專案：填的是舊內容，存完一起關掉', async () => {
    let finish: (value: { ok: boolean }) => void = () => {};
    saveProject.mockReturnValueOnce(new Promise((resolve) => { finish = resolve; }));
    await show();
    await openEdit();
    fireEvent.change(field('field_root_path'), { target: { value: 'D:/Moved' } });
    save();
    await openEdit(OTHER);
    await openEdit();
    expect(field('field_root_path')).toHaveValue('D:/GameDev');
    await act(async () => finish({ ok: true }));
    expect(screen.queryByText(t('edit_form_title'))).not.toBeInTheDocument();
  });

  it('編輯與刪除在手機上一直看得到（滑過才出現只限大螢幕），鍵盤移到時也看得到', async () => {
    await show();
    const actions = screen.getByRole('button', { name: t('edit_project_aria', { name: PROJECT.name }) }).parentElement;
    expect(actions?.className).toMatch(/(^| )opacity-100( |$)/);
    expect(actions?.className).not.toMatch(/(^| )opacity-0( |$)/);
    expect(actions?.className).toContain('md:group-focus-within:opacity-100');
  });

  it('取消：不存', async () => {
    await show();
    const pencil = screen.getByRole('button', { name: t('edit_project_aria', { name: PROJECT.name }) });
    pencil.focus();
    await openEdit();
    fireEvent.click(screen.getByRole('button', { name: t('cancel_button') }));
    expect(pencil).toHaveFocus(); // 焦點回到剛才按的那張卡
    expect(screen.queryByText(t('edit_form_title'))).not.toBeInTheDocument();
    expect(saveProject).not.toHaveBeenCalled();
  });

  it.each([
    ['刪掉正在編輯的專案：重抓，表單收起（不然按儲存會把它建回來）', PROJECT, false],
    ['刪掉別的專案：重抓，編輯中的表單留著', OTHER, true],
  ])('%s', async (_name, deleted, stays) => {
    deleteProject.mockResolvedValueOnce({ ok: true });
    await show();
    await openEdit();
    fireEvent.click(screen.getByRole('button', { name: t('delete_project_aria', { name: deleted.name }) }));
    await act(async () => { await confirmToast.mock.calls[0][1](); });
    expect(deleteProject).toHaveBeenCalledWith(deleted.id);
    expect(refreshProjects).toHaveBeenCalledTimes(1);
    expect(refreshSessions).toHaveBeenCalledTimes(1); // 對話的專案欄被清掉、版本變了
    expect(screen.queryByText(t('edit_form_title')) !== null).toBe(stays);
  });

  it('刪不掉：提示，不重抓', async () => {
    deleteProject.mockResolvedValueOnce({ ok: false });
    await show();
    fireEvent.click(screen.getByRole('button', { name: t('delete_project_aria', { name: PROJECT.name }) }));
    await act(async () => { await confirmToast.mock.calls[0][1](); });
    expect(toast.error).toHaveBeenCalledWith(t('delete_failed'));
    expect(refreshProjects).not.toHaveBeenCalled();
    expect(refreshSessions).not.toHaveBeenCalled();
  });

  it('有專用空間：範例寫它底下的資料夾，並說要先建好', async () => {
    fetchProjectSpace.mockResolvedValue({ space: '/app/workspace/touka-projects', newFolder: null });
    await show();
    fireEvent.click(screen.getByRole('button', { name: t('add_project_button') }));
    const example = t('field_root_path_example', { path: '/app/workspace/touka-projects/MyApp' });
    expect(await screen.findByPlaceholderText(example)).toBe(field('field_root_path'));
    const hint = t('project_space_hint', { space: '/app/workspace/touka-projects' });
    expect(within(document.body).getByText(hint)).toBeInTheDocument();
  });

  it('沒有專用空間：維持本機路徑的範例，沒有那句提示', async () => {
    await show();
    fireEvent.click(screen.getByRole('button', { name: t('add_project_button') }));
    const example = t('field_root_path_example', { path: 'D:/Projects/MyApp' });
    expect(field('field_root_path')).toHaveAttribute('placeholder', example);
    expect(document.body.textContent).not.toContain('touka-projects');
  });
});
