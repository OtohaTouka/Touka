/**
 * ADR-0355：統計頁的核准卡區塊——數字、翻譯、7／30 天、資料起日、不算在內的那一行；非管理員整塊不顯示。
 */
import { fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { ApprovalStatsState } from '@/hooks/useApprovalStats';
const hook = vi.hoisted(() => ({ state: { status: 'loading' } as ApprovalStatsState, days: [] as number[] }));
vi.mock('@/hooks/useApprovalStats', () => ({
  useApprovalStats: (_active: boolean, days: number) => {
    hook.days.push(days);
    return hook.state;
  },
}));
import { ApprovalStats } from '../ApprovalStats';
import { errorMsg } from '@/lib/error_handler';

const DATA = {
  days: 7,
  oldest_epoch: 1_765_000_000,
  cards_total: 5,
  by_outcome: [{ code: 'rejected', count: 3 }, { code: 'approved', count: 2 }, { code: 'lapsed', count: 1 }, { code: 'card_stale', count: 1 }],
  by_reason: [{ code: 'auto_review', count: 4 }, { code: 'human_only', count: 1 }],
  by_surface: [{ code: 'tool', count: 5 }],
  by_review_code: [{ code: 'p7_breaker', count: 1 }, { code: 'model', count: 3 }],
  top_tools: [{ tool: 'execute_command', count: 4 }],
  reviews_total: 9,
  reviews_asked_model: 7,
  reviews_by_code: [{ code: 'model', count: 7 }, { code: 'p7_breaker', count: 2 }],
  grants_by_code: [{ code: 'grant_created', count: 4 }],
  by_human_only_detail: [{ code: 'F8', count: 1 }, { code: 'write_redirect', count: 2 }],
  blocks_by_code: [{ code: 'yolo_chained', count: 3 }],
  auto_allows_by_code: [{ code: 'readonly_command', count: 6 }],
  reviews_by_verdict: [{ code: 'allow', count: 4 }, { code: 'escalate', count: 5 }],
  per_day: [{ date: '2026-12-15', count: 5 }],
  skipped_rows: 0,
  not_counted: ['mcp_forms', 'local_helper'],
} as const;

const show = () => render(<ApprovalStats isActive isOpen toggle={() => undefined} />);

beforeEach(() => {
  hook.days = [];
});

describe('ApprovalStats', () => {
  it('顯示總數、分類翻譯、資料起日與不算在內的審批畫面', () => {
    hook.state = { status: 'ready', data: DATA as never };
    show();
    expect(screen.getByTestId('approval-stats-totals')).toHaveTextContent('核准卡 5 張');
    expect(screen.getByTestId('approval-stats-totals')).toHaveTextContent('審查 9 次，其中問了模型 7 次');
    expect(screen.getByTestId('approval-stats-review-code')).toHaveTextContent('連續被擋暫停');
    expect(screen.getByTestId('approval-stats-reason')).toHaveTextContent('審查員轉人');
    expect(screen.getByTestId('approval-stats-tools')).toHaveTextContent('execute_command');
    expect(screen.getByTestId('approval-stats-oldest')).toHaveTextContent('資料從 2025/12/6 開始');
    expect(screen.getByTestId('approval-stats-not-counted')).toHaveTextContent('MCP 表單、本機小幫手');
    // 第二批 A3：只有人能核准的原因、沒跳卡就被擋的次數
    expect(screen.getByTestId('approval-stats-human-only-detail')).toHaveTextContent('只有人能核准的原因');
    expect(screen.getByTestId('approval-stats-human-only-detail')).toHaveTextContent('底線 F8：推送或改寫 git 紀錄');
    expect(screen.getByTestId('approval-stats-human-only-detail')).toHaveTextContent('> 寫進檔案');
    expect(screen.getByTestId('approval-stats-blocks')).toHaveTextContent('YOLO 串接指令被擋');
    // ADR-0371：只看不改的指令沒問審查員就跑
    expect(screen.getByTestId('approval-stats-auto-allows')).toHaveTextContent('不用問就跑');
    expect(screen.getByTestId('approval-stats-auto-allows')).toHaveTextContent('只看不改的指令（沒問審查員）');
    expect(screen.getByTestId('approval-stats-auto-allows')).toHaveTextContent('6');
    // ADR-0366：超過 1 小時沒操作而收回的卡
    expect(screen.getByTestId('approval-stats-outcome')).toHaveTextContent('沒人在場而收回');
    expect(screen.getByTestId('approval-stats-outcome')).toHaveTextContent('情況變了而作廢');
  });

  it('切 30 天重讀；新數字回來前整塊還在、說明還是舊的數字', () => {
    hook.state = { status: 'ready', data: DATA as never };
    show();
    expect(screen.queryByTestId('approval-stats-loading')).toBeNull();
    fireEvent.click(screen.getByText('最近 30 天'));
    expect(hook.days.at(-1)).toBe(30);
    expect(screen.getByText('核准卡統計')).toBeInTheDocument();
    expect(screen.getByTestId('approval-stats-loading')).toBeInTheDocument();
    expect(screen.getByTestId('approval-stats-totals')).toBeInTheDocument();
  });

  it('非管理員：整塊（含標題）不顯示', () => {
    hook.state = { status: 'hidden' };
    show();
    expect(screen.queryByText('核准卡統計')).toBeNull();
  });

  it('讀不到：顯示稍後再試', () => {
    hook.state = { status: 'error' };
    show();
    expect(screen.getByText('統計現在讀不到，請稍後再試。')).toBeInTheDocument();
  });

  it('要先完成本人驗證：顯示那個錯誤，不悄悄消失', () => {
    hook.state = { status: 'error', code: 'AUTH_STEP_UP_REQUIRED' };
    show();
    expect(screen.getByText('核准卡統計')).toBeInTheDocument();
    expect(screen.getByText(errorMsg('AUTH_STEP_UP_REQUIRED'))).toBeInTheDocument();
  });

  it('沒有資料時說還沒有資料；有讀不懂的列也要看得到', () => {
    const empty = {
      cards_total: 0, reviews_total: 0, grants_by_code: [], blocks_by_code: [], auto_allows_by_code: [],
    };
    hook.state = { status: 'ready', data: { ...DATA, ...empty } as never };
    const { unmount } = show();
    expect(screen.getByText('還沒有資料。')).toBeInTheDocument();
    expect(screen.queryByTestId('approval-stats-skipped')).toBeNull();
    unmount();
    hook.state = { status: 'ready', data: { ...DATA, ...empty, skipped_rows: 4 } as never };
    show();
    expect(screen.getByTestId('approval-stats-skipped')).toHaveTextContent('有 4 列讀不懂，沒算進來。');
  });

  it('只有被擋或授權清單的資料也照常顯示，不說還沒有資料', () => {
    const empty = {
      cards_total: 0, reviews_total: 0, grants_by_code: [], blocks_by_code: [], auto_allows_by_code: [],
    };
    hook.state = {
      status: 'ready',
      data: { ...DATA, ...empty, blocks_by_code: [{ code: 'no_approval_channel', count: 2 }] } as never,
    };
    const { unmount } = show();
    expect(screen.queryByText('還沒有資料。')).toBeNull();
    expect(screen.getByTestId('approval-stats-blocks')).toHaveTextContent('沒有人能核准');
    unmount();
    hook.state = {
      status: 'ready',
      data: { ...DATA, ...empty, grants_by_code: [{ code: 'grant_created', count: 1 }] } as never,
    };
    show();
    expect(screen.queryByText('還沒有資料。')).toBeNull();
    expect(screen.getByTestId('approval-stats-grants')).toBeInTheDocument();
  });

  it('只有不用問就跑的資料也照常顯示', () => {
    const empty = {
      cards_total: 0, reviews_total: 0, grants_by_code: [], blocks_by_code: [], auto_allows_by_code: [],
    };
    hook.state = {
      status: 'ready',
      data: { ...DATA, ...empty, auto_allows_by_code: [{ code: 'readonly_command', count: 1 }] } as never,
    };
    show();
    expect(screen.queryByText('還沒有資料。')).toBeNull();
    expect(screen.getByTestId('approval-stats-auto-allows')).toHaveTextContent('只看不改的指令');
  });

  it('還在讀取：先不畫，避免管理員代打看到標題閃一下', () => {
    hook.state = { status: 'loading' };
    show();
    expect(screen.queryByText('核准卡統計')).toBeNull();
  });
});
