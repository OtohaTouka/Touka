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
const approvals = vi.hoisted(() => ({ status: 'hidden' as 'hidden' | 'error' }));
vi.mock('@/hooks/useApprovalStats', () => ({ useApprovalStats: () => ({ status: approvals.status }) }));
import { SystemMonitoringView } from '../SystemMonitoringView';

describe('SystemMonitoringView（ADR-0311）', () => {
  it('Token 用量區放快取命中率與價目表資訊', () => {
    render(<SystemMonitoringView isActive />);
    expect(screen.getByTestId('cache-hit-Alice-Anthropic')).toHaveTextContent('50%');
    expect(screen.getByTestId('pricing-note')).toHaveTextContent('2026-11-10');
  });
});

describe('SystemMonitoringView × 核准卡統計（ADR-0355）', () => {
  it('人類管理員才有這塊', () => {
    approvals.status = 'hidden';
    const { unmount } = render(<SystemMonitoringView isActive />);
    expect(screen.queryByText('核准卡統計')).toBeNull();
    unmount();
    approvals.status = 'error';
    render(<SystemMonitoringView isActive />);
    expect(screen.getByText('核准卡統計')).toBeInTheDocument();
  });
});
