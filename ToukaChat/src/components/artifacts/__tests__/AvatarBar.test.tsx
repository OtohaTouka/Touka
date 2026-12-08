/**
 * ADR-0351 PR 4：成品面板底下的形象列。沒有形象也沒有問題時不出現；說明另起一行，
 * 讀不到的原因、抓不到幾張、略過幾個檔案（原因代碼，不帶名稱）一起說。
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import { AvatarBar } from '../AvatarBar';
import { useArtifacts } from '@/hooks/useArtifacts';
import { useAvatarStatus } from '@/hooks/useAvatarSync';
import { AVATAR_ARTIFACT_ID } from '@/lib/avatar/avatarFrame';

vi.mock('react-i18next', () => ({
  useTranslation: () => ({ t: (key: string, options?: Record<string, unknown>) => (options ? `${key} ${JSON.stringify(options)}` : key) }),
}));

const avatar = { id: AVATAR_ARTIFACT_ID, title: '形象', type: 'react' as const, content: 'x', nodeId: 'touka-avatar:v1.1', sessionId: 'home' };
const reload = vi.fn();

beforeEach(() => {
  reload.mockReset();
  useArtifacts.setState({ artifacts: [], avatar: null, currentArtifactId: null });
  useAvatarStatus.setState({ problem: null, missing: 0, skipped: { count: 0, reasons: [] }, reload });
});

describe('AvatarBar', () => {
  it('沒有形象也沒有問題時不出現', () => {
    const { container } = render(<AvatarBar />);
    expect(container.innerHTML).toBe('');
  });

  it('有形象：切到形象、重新載入；選著時切換鈕灰掉', () => {
    useArtifacts.setState({ avatar, currentArtifactId: null });
    render(<AvatarBar />);
    fireEvent.click(screen.getByRole('button', { name: /artifacts.avatar.show/ }));
    expect(useArtifacts.getState().currentArtifactId).toBe(AVATAR_ARTIFACT_ID);
    expect(screen.getByRole('button', { name: /artifacts.avatar.show/ })).toBeDisabled();
    fireEvent.click(screen.getByRole('button', { name: /artifacts.avatar.reload/ }));
    expect(reload).toHaveBeenCalledTimes(1);
  });

  it('說明另起一行：抓不到幾張、略過幾個檔案與原因代碼一起說，不帶圖片名稱', () => {
    useArtifacts.setState({ avatar });
    useAvatarStatus.setState({ missing: 2, skipped: { count: 3, reasons: ['not_image', 'too_large'] } });
    render(<AvatarBar />);
    const notice = screen.getByText(/artifacts.avatar.missing_images/);
    expect(notice.tagName).toBe('P');
    expect(notice.textContent).toBe(
      `artifacts.avatar.missing_images ${JSON.stringify({ count: 2 })} · artifacts.avatar.skipped_files ${JSON.stringify({ count: 3, reasons: 'not_image, too_large' })}`,
    );
  });

  it('讀不到（沒有形象）時也出現、說原因', () => {
    useAvatarStatus.setState({ problem: { code: 'AVATAR_SOURCE_UNAVAILABLE', reason: 'missing_entry' } });
    render(<AvatarBar />);
    expect(screen.getByText(/artifacts.avatar.unavailable/).textContent).toContain('"reason":"missing_entry"');
    expect(screen.queryByRole('button', { name: /artifacts.avatar.show/ })).toBeNull();
  });
});
