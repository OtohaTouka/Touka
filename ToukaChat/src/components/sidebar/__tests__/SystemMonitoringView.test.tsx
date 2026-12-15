import { describe, it, expect, vi } from 'vitest';
import { render, screen } from '@testing-library/react';

vi.mock('@/hooks/useSystemMonitoring', () => ({
  useSystemMonitoring: () => ({
    latency: '1ms', connected: true, activeModels: [], healthStats: null, vaultHealth: null,
    tokenUsage: {},
    cacheHitRates: { Alice: { Anthropic: 0.5 } },
    pricing: { verified_at: '2026-11-10', has_override: false, estimated_models: [] },
    dailyQuota: null, backgroundActivity: {}, interruptedRuns: [], failedHandovers: [], memStats: null,
  }),
}));
const approvals = vi.hoisted(() => ({ status: 'hidden' as 'hidden' | 'error', role: 'admin', calls: 0 }));
vi.mock('@/hooks/useApprovalStats', () => ({
  useApprovalStats: () => {
    approvals.calls += 1;
    return { status: approvals.status };
  },
}));
vi.mock('@/contexts/AuthContext', () => ({ useAuth: () => ({ user: { role: approvals.role } }) }));
import { SystemMonitoringView } from '../SystemMonitoringView';

describe('SystemMonitoringView（ADR-0311）', () => {
  it('Token 用量區放快取命中率與價目表資訊', () => {
    render(<SystemMonitoringView isActive />);
    expect(screen.getByTestId('cache-hit-Alice-Anthropic')).toHaveTextContent('50%');
    expect(screen.getByTestId('pricing-note')).toHaveTextContent('2026-11-10');
  });
});

describe('SystemMonitoringView × 核准卡統計（ADR-0355）', () => {
  it('不是管理員：不掛這塊，也不抓資料', () => {
    approvals.role = 'normal';
    approvals.status = 'error';
    approvals.calls = 0;
    render(<SystemMonitoringView isActive />);
    expect(screen.queryByText('核准卡統計')).toBeNull();
    expect(approvals.calls).toBe(0);
  });

  it('管理員：有這塊；代打收到 403 時藏起來', () => {
    approvals.role = 'admin';
    approvals.status = 'error';
    const { unmount } = render(<SystemMonitoringView isActive />);
    expect(screen.getByText('核准卡統計')).toBeInTheDocument();
    unmount();
    approvals.status = 'hidden';
    render(<SystemMonitoringView isActive />);
    expect(screen.queryByText('核准卡統計')).toBeNull();
  });
});
