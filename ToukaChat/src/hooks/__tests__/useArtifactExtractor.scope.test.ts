/**
 * ADR-0339：換帳號、換後端時，記憶體裡的成品預覽結果一起清掉，不帶到新的身分。
 */
import { describe, it, expect, vi } from 'vitest';
import { renderHook } from '@testing-library/react';
import { useArtifactExtractor } from '@/hooks/useArtifactExtractor';
import { recordRenderCheck, renderChecksBefore } from '@/lib/artifacts/renderCheckResults';
import type { TreeHistory } from '@/lib/tree_history';

const scope = vi.hoisted(() => ({ current: true, notify: [] as Array<() => void> }));
vi.mock('@/lib/connections', () => ({
  captureRequestScope: () => ({ proxyOrigin: 'http://synthetic', authenticatedPrincipalId: 'a', authEpoch: 1 }),
  isRequestScopeCurrent: () => scope.current,
  subscribeCredentialScope: (fn: () => void) => { scope.notify.push(fn); return () => {}; },
}));

const tree = {
  messages: {
    a1: { id: 'a1', parentId: null, role: 'assistant', content: '', childrenIds: ['u2'], timestamp: 1 },
    u2: { id: 'u2', parentId: 'a1', role: 'user', content: '', childrenIds: [], timestamp: 2 },
  },
  currentId: 'u2',
} as TreeHistory;
const TURN = { group: false, incognito: false };

describe('useArtifactExtractor：換身分時清掉預覽結果', () => {
  it('身分沒變不清；換了就清', () => {
    renderHook(() => useArtifactExtractor('s1', false, { messages: {}, currentId: null }));
    recordRenderCheck('a1', '<p>x</p>', { kind: 'web', title: 'Page', status: 'error', problems: ['boom'] });
    scope.notify.forEach((fn) => fn());
    expect(renderChecksBefore(tree, 'u2', TURN)?.items).toHaveLength(1);
    scope.current = false;
    scope.notify.forEach((fn) => fn());
    expect(renderChecksBefore(tree, 'u2', TURN)).toBeUndefined();
  });
});
