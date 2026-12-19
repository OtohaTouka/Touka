/**
 * 右欄（ADR-0343 PR 4）：任務清單分頁的名字走翻譯（兩種語言），內容是任務清單完整版。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import i18n from '@/lib/i18n';
import { useArtifacts } from '@/hooks/useArtifacts';
import RightSidebar from '../RightSidebar';

vi.mock('../task-list/TaskListPanel', () => ({ default: () => <div data-testid="task-list-panel" /> }));
vi.mock('../artifacts/ArtifactView', () => ({ default: () => null }));
vi.mock('../projects/ProjectSidebarView', () => ({ default: () => null }));
vi.mock('../sidebar/SystemMonitoringView', () => ({ SystemMonitoringView: () => null }));
vi.mock('../sidebar/DebugMonitoringView', () => ({ DebugMonitoringView: () => null }));
vi.mock('../sidebar/DegradedBanner', () => ({ DegradedBanner: () => null }));
vi.mock('../sidebar/MemoryNoticeBar', () => ({ MemoryNoticeBar: () => null }));
vi.mock('../sidebar/SystemNoticeBar', () => ({ SystemNoticeBar: () => null }));
vi.mock('../sidebar/IsolationBanner', () => ({ IsolationBanner: () => null }));
vi.mock('@/lib/SystemStatusContext', () => ({
  useSystemStatus: () => ({ status: { systemDegraded: false, memoryNotices: [], systemNotices: [] } }),
}));

describe('RightSidebar 的任務清單分頁', () => {
  beforeEach(() => useArtifacts.setState({ activeTab: 'system', artifacts: [] }));
  afterEach(async () => {
    await i18n.changeLanguage('zh-TW');
  });

  it.each(['zh-TW', 'en'])('分頁名走翻譯（%s）', async (language) => {
    await i18n.changeLanguage(language);
    render(<RightSidebar isOpen onClose={() => {}} />);
    expect(screen.getByRole('button', { name: i18n.t('task_list.tab') })).toBeTruthy();
    expect(screen.queryByText('MISSION')).toBeNull();
  });

  it('點分頁顯示任務清單完整版', () => {
    render(<RightSidebar isOpen onClose={() => {}} />);
    fireEvent.click(screen.getByRole('button', { name: i18n.t('task_list.tab') }));
    expect(screen.getByTestId('task-list-panel')).toBeTruthy();
  });
});
