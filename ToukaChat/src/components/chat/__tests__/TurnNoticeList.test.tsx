/**
 * ADR-0322 PR 2b：回覆下方的小提示。種類照 i18n 顯示，參數當純文字。
 * chat-readability A2：整回合的警告（工具輪或花費用完、中斷、拒答、幻覺警告等）用醒目的顏色、一律顯示；
 * 單一工具的灰字可收合，已經有同一個工具編號的工具列時不重複列出（對不上的照列，舊資料沒有編號照列）。
 */
import { afterEach, describe, it, expect } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import i18n from '@/lib/i18n';
import { addNotice } from '@/lib/chat/turnNotices';
import { TurnNoticeList } from '../TurnNoticeList';

describe('TurnNoticeList', () => {
  it('shows turn-wide warnings prominently and keeps routine tool timing folded', () => {
    render(<TurnNoticeList notices={[
      { kind: 'tool_finished', params: { tool: 'read', time: '10:00' } },
      { kind: 'rounds_exhausted', params: { rounds: 12 } },
      { kind: 'interrupted', params: {} },
    ]} />);
    const warnings = screen.getByTestId('turn-warning-list');
    expect(warnings).toHaveTextContent('工具輪額度已盡（12 輪），進行最後總結。');
    expect(warnings).toHaveTextContent('已由使用者中斷。');
    expect(warnings.className).toMatch(/status-warning/);
    expect(screen.getByText('系統提示（1）')).toBeInTheDocument();
    expect(screen.getByRole('button')).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByText('read 完成：10:00')).not.toBeInTheDocument();
  });

  it('starts folded when every notice is routine tool timing', () => {
    render(<TurnNoticeList notices={[{ kind: 'tool_finished', params: { tool: 'read', time: '10:00' } }]} />);
    const button = screen.getByRole('button');
    expect(button).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByText('read 完成：10:00')).not.toBeInTheDocument();
    expect(screen.queryByTestId('turn-warning-list')).not.toBeInTheDocument();
    fireEvent.click(button);
    expect(screen.getByText('read 完成：10:00')).toBeInTheDocument();
  });

  it('opens the tool notes when a failure arrives later in a live reply, unless the user chose', () => {
    const timing = { kind: 'tool_finished' as const, params: { tool: 'read', time: '10:00' } };
    const failed = { kind: 'tool_failed' as const, params: { tool: 'read' } };
    const { rerender } = render(<TurnNoticeList notices={[timing]} />);
    expect(screen.getByRole('button')).toHaveAttribute('aria-expanded', 'false');
    rerender(<TurnNoticeList notices={[timing, failed]} />);
    expect(screen.getByRole('button')).toHaveAttribute('aria-expanded', 'true');
    fireEvent.click(screen.getByRole('button'));
    rerender(<TurnNoticeList notices={[timing, failed, failed]} />);
    expect(screen.getByRole('button')).toHaveAttribute('aria-expanded', 'false');
  });

  it('does not repeat a tool note whose tool already has a row, and opens for the ones that do not match', () => {
    render(<TurnNoticeList stepIds={new Set(['c1'])} notices={[
      { kind: 'tool_failed', params: { tool: 'read', call_id: 'c1' } },
      { kind: 'review_denied', params: { tool: 'exec', call_id: 'c2' } },
      { kind: 'hook_denied', params: { tool: 'old' } },
    ]} />);
    expect(screen.getByText('系統提示（2）')).toBeInTheDocument();
    // 對不上的沒有工具列可看，有攔截就照舊打開
    expect(screen.getByRole('button')).toHaveAttribute('aria-expanded', 'true');
    expect(screen.queryByText('read 執行失敗')).not.toBeInTheDocument();
    expect(screen.getByText('審查員不准，沒有執行：exec')).toBeInTheDocument();
    expect(screen.getByText('hook 拒絕：old')).toBeInTheDocument();
  });

  it('keeps unmatched routine timing folded in the ordered layout', () => {
    render(<TurnNoticeList stepIds={new Set(['c1'])} notices={[
      { kind: 'tool_finished', params: { tool: 'read', time: '10:00', call_id: 'gone' } },
    ]} />);
    expect(screen.getByRole('button')).toHaveAttribute('aria-expanded', 'false');
  });

  it('shows only warnings when every tool note already has a row', () => {
    render(<TurnNoticeList stepIds={new Set(['c1'])} notices={[
      { kind: 'tool_finished', params: { tool: 'read', time: '10:00', call_id: 'c1' } },
      { kind: 'refusal', params: { detail: '' } },
    ]} />);
    expect(screen.queryByRole('button')).not.toBeInTheDocument();
    expect(screen.getByTestId('turn-warning-list')).toHaveTextContent('模型拒絕回答。');
  });

  it('renders params as literal text', () => {
    const hostile = '<img src=x onerror=alert(1)>';
    const { container } = render(<TurnNoticeList notices={[{ kind: 'tool_blocked', params: { tool: hostile } }]} />);
    expect(screen.getByText(`攔截未授權調用：${hostile}`)).toBeInTheDocument();
    expect(container.querySelector('img')).toBeNull();
  });

  it('shows how many earlier tool results were cleared to make room (ADR-0368)', () => {
    render(<TurnNoticeList notices={[{ kind: 'context_trimmed', params: { count: 3 } }]} />);
    expect(screen.getByTestId('turn-warning-list')).toHaveTextContent(
      '已清掉較早的 3 個工具結果，騰出空間讓這一輪繼續做。',
    );
  });

  it('draws a divider when earlier content was condensed, not a warning (ADR-0369)', () => {
    render(<TurnNoticeList notices={[{ kind: 'context_compacted', params: { before_k: 180, after_k: 40 } }]} />);
    const divider = screen.getByTestId('turn-compaction-divider');
    expect(divider).toHaveAttribute('role', 'separator');
    expect(divider).toHaveTextContent('較早的內容已整理（約 180K→40K token）');
    expect(screen.queryByTestId('turn-warning-list')).toBeNull();
  });

  it('draws a quiet divider for a reply that went on by itself, and keeps only the latest (ADR-0373)', () => {
    const first = addNotice([], { kind: 'auto_continued', params: { n: 1, max: 3 } });
    const both = addNotice(first, { kind: 'auto_continued', params: { n: 2, max: 3 } });
    render(<TurnNoticeList notices={both} />);
    expect(screen.getByRole('separator')).toHaveTextContent('寫到輸出上限，自動接著寫（2/3）');
    expect(screen.queryByTestId('turn-warning-list')).toBeNull();
  });

  it('warns when condensing did not make it fit (ADR-0369)', () => {
    render(<TurnNoticeList notices={[{ kind: 'context_compaction_stuck', params: {} }]} />);
    expect(screen.getByTestId('turn-warning-list')).toHaveTextContent('整理過較早的內容仍然放不下');
  });

  describe('in English', () => {
    afterEach(async () => {
      await i18n.changeLanguage('zh-TW');
    });

    it.each([
      [1, 'Cleared 1 earlier tool result to make room; this turn goes on.'],
      [3, 'Cleared 3 earlier tool results to make room; this turn goes on.'],
    ])('says one or many cleared results (%i)', async (count, text) => {
      await i18n.changeLanguage('en');
      render(<TurnNoticeList notices={[{ kind: 'context_trimmed', params: { count } }]} />);
      expect(screen.getByTestId('turn-warning-list')).toHaveTextContent(text);
    });
  });

  it('renders nothing without notices', () => {
    const { container } = render(<TurnNoticeList notices={[]} />);
    expect(container).toBeEmptyDOMElement();
  });
});
