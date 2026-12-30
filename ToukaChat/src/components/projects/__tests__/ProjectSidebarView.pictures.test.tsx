/** 檔案清單裡的圖（ADR-0392）：那一列是按鈕，開同一個放大畫面；資料夾和其他檔不變。 */
import { expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen } from '@testing-library/react';
import { ProjectPictures } from '@/lib/projectPictures';
import ProjectSidebarView from '../ProjectSidebarView';

const file = (path: string) => ({ name: path.split('/').at(-1) as string, path, type: 'file', size: 1 });
const tree = [
  { name: 'renders', path: 'renders', type: 'directory', children: [file('renders/第 3 輪.PNG'), file('renders/notes.md')] },
  { name: 'touka-projects', path: 'touka-projects', type: 'directory', children: [], other_projects: true },
  file('logo.svg'), file('readme.md'), file('old.bmp'),
];
const read = { // 同一組函式：換新的函式會被當成要重讀
  fetchProjectOverview: async () => ({ project: { id: 'p1', name: 'Game', root_path: '/ws' }, recent_audits: [], sessions: [], agents: [] }),
  fetchProjectFiles: async () => tree,
};
vi.mock('@/hooks/useProjects', () => ({ useProjects: () => read }));
vi.mock('@/lib/providers/ProjectProvider', () => ({ useProjects: () => ({ projects: [{ id: 'p1', name: 'Game', root_path: '/ws' }], refreshProjects: vi.fn() }) }));
vi.mock('@/lib/providers/ChatProvider', () => ({ useChat: () => ({ activeSessionId: 's1', handleSwitchSession: vi.fn() }) }));
vi.mock('@/lib/providers/SessionActivityProvider', () => ({ useSessionActivity: () => ({ statusOf: () => 'idle' }) }));
vi.mock('@/lib/providers/SessionListProvider', () => ({ useSessionList: () => ({ sessions: [{ id: 's1', project_id: 'p1' }] }) }));
vi.mock('../WorkspaceSettings', () => ({ default: () => null }));
vi.mock('../ProjectReviewerRules', () => ({ default: () => null }));
vi.mock('../ProjectReviewGrants', () => ({ default: () => null }));
vi.mock('../GitPanel', () => ({ default: () => null }));

it('圖片列是按鈕，點了開放大畫面；資料夾照樣展開，其他檔點不了', async () => {
  const openPicture = vi.fn();
  await act(async () => {
    render(
      <ProjectPictures.Provider value={{ projectId: 'p1', onComputer: false, openPicture }}>
        <ProjectSidebarView isOpen />
      </ProjectPictures.Provider>,
    );
  });
  fireEvent.click(screen.getByRole('button', { name: 'logo.svg' }));
  expect(openPicture).toHaveBeenLastCalledWith('logo.svg');
  const folder = screen.getByRole('button', { name: 'renders' });
  expect(folder).toHaveAttribute('aria-expanded', 'false');
  fireEvent.click(folder);
  fireEvent.click(screen.getByRole('button', { name: '第 3 輪.PNG' }));
  expect(openPicture).toHaveBeenLastCalledWith('renders/第 3 輪.PNG');
  for (const name of ['readme.md', 'old.bmp', 'notes.md']) {
    expect(screen.getByText(name)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name })).toBeNull();
  }
  // 放其他專案的那個資料夾：說為什麼是空的；別的資料夾不說（ADR-0332）
  const note = screen.getAllByText('裡面是其他專案的資料夾，這裡不列');
  expect(note).toHaveLength(1);
  expect(note[0].previousElementSibling).toBe(screen.getByRole('button', { name: 'touka-projects' }));
});
