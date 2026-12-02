/**
 * 專案的「給審查員的規則」編輯區（ADR-0340 E3）：能改的人看得到匯入與儲存；匯入只放進欄位、
 * 按儲存才寫入；超過上限存不進去；不能改的人只能看。
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { toast } from 'sonner';
import i18n from '@/lib/i18n';
import { errorMsg } from '@/lib/error_handler';
import ProjectReviewerRules from '../ProjectReviewerRules';

const save = vi.fn();
const importFromAgentsFile = vi.fn();
let view: { rules: string; can_edit: boolean; max_chars: number } | null;

vi.mock('sonner', () => ({ toast: { error: vi.fn(), success: vi.fn(), message: vi.fn(), warning: vi.fn() } }));
vi.mock('@/hooks/useProjectReviewerRules', () => ({
  useProjectReviewerRules: () => ({ view, isLoading: false, save, importFromAgentsFile }),
}));

const field = () =>
  screen.getByRole('textbox', { name: i18n.t('projects.reviewer_rules.field_label') }) as HTMLTextAreaElement;
const button = (key: string) => screen.getByRole('button', { name: i18n.t(`projects.reviewer_rules.${key}`) });

describe('ProjectReviewerRules', () => {
  beforeEach(() => {
    save.mockReset();
    importFromAgentsFile.mockReset();
    vi.mocked(toast.error).mockReset();
    vi.mocked(toast.success).mockReset();
    vi.mocked(toast.message).mockReset();
    vi.mocked(toast.warning).mockReset();
    view = { rules: 'Never push.', can_edit: true, max_chars: 20 };
  });

  it('顯示目前的規則；沒改過時不能按儲存', () => {
    render(<ProjectReviewerRules projectId="p1" />);
    expect(field().value).toBe('Never push.');
    expect(button('save')).toBeDisabled();
  });

  it('改了再按儲存 → 存欄位裡的內容', async () => {
    save.mockResolvedValueOnce({ ok: true });
    render(<ProjectReviewerRules projectId="p1" />);
    fireEvent.change(field(), { target: { value: 'Never delete.' } });
    fireEvent.click(button('save'));
    await waitFor(() => expect(save).toHaveBeenCalledWith('Never delete.'));
    expect(toast.success).toHaveBeenCalledWith(i18n.t('projects.reviewer_rules.saved'));
  });

  it('匯入只放進欄位、不存', async () => {
    importFromAgentsFile.mockResolvedValueOnce({
      ok: true, text: '# from file', chars: 11, too_long: false, hidden_removed: 0,
    });
    render(<ProjectReviewerRules projectId="p1" />);
    fireEvent.click(button('import'));
    await waitFor(() => expect(field().value).toBe('# from file'));
    expect(save).not.toHaveBeenCalled();
    expect(button('save')).not.toBeDisabled();
    expect(toast.warning).not.toHaveBeenCalled();
  });

  it('匯入時伺服器拿掉了看不見的字元 → 告訴人拿掉幾個', async () => {
    importFromAgentsFile.mockResolvedValueOnce({
      ok: true, text: 'Never push.', chars: 11, too_long: false, hidden_removed: 3,
    });
    render(<ProjectReviewerRules projectId="p1" />);
    fireEvent.click(button('import'));
    await waitFor(() =>
      expect(toast.warning).toHaveBeenCalledWith(i18n.t('projects.reviewer_rules.hidden_removed', { n: 3 })),
    );
    expect(i18n.t('projects.reviewer_rules.hidden_removed', { n: 3 })).toContain('3');
  });

  it('超過上限 → 標紅、說明、存不進去', async () => {
    importFromAgentsFile.mockResolvedValueOnce({
      ok: true, text: 'x'.repeat(21), chars: 21, too_long: true, hidden_removed: 0,
    });
    render(<ProjectReviewerRules projectId="p1" />);
    fireEvent.click(button('import'));
    await waitFor(() => expect(field().value).toHaveLength(21));
    expect(screen.getByText(i18n.t('projects.reviewer_rules.too_long', { max: 20 }))).toBeInTheDocument();
    expect(button('save')).toBeDisabled();
    expect(toast.message).toHaveBeenCalledWith(i18n.t('projects.reviewer_rules.imported_too_long', { max: 20 }));
  });

  it('匯入失敗 → 說出伺服器給的原因', async () => {
    importFromAgentsFile.mockResolvedValueOnce({ ok: false, code: 'PROJECT_RULES_FILE_MISSING' });
    render(<ProjectReviewerRules projectId="p1" />);
    fireEvent.click(button('import'));
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith(errorMsg('PROJECT_RULES_FILE_MISSING')));
    expect(field().value).toBe('Never push.');
  });

  it('不能改的人：只能看，沒有匯入與儲存', () => {
    view = { rules: 'Never push.', can_edit: false, max_chars: 20 };
    render(<ProjectReviewerRules projectId="p1" />);
    expect(field()).toHaveAttribute('readonly');
    expect(screen.queryByRole('button')).toBeNull();
    expect(screen.getByText(i18n.t('projects.reviewer_rules.read_only'))).toBeInTheDocument();
  });

  it('讀不到規則時整區不顯示', () => {
    view = null;
    const { container } = render(<ProjectReviewerRules projectId="p1" />);
    expect(container).toBeEmptyDOMElement();
  });
});
