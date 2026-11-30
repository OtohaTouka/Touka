/**
 * artifact-feedback PR 1：成品清單一律舊的在前（編號 1～N 由舊到新），回覆結束停在最新的；
 * 其他重新擷取時原本選的還在就保留。用真的 store 加真的擷取，不靠 mock 的順序。
 */
import { describe, it, expect, beforeEach, vi } from 'vitest';
import { act, renderHook } from '@testing-library/react';
import { useArtifacts } from '@/hooks/useArtifacts';
import { useArtifactExtractor } from '@/hooks/useArtifactExtractor';
import type { TreeHistory } from '@/lib/tree_history';

vi.mock('@/lib/connections', () => ({
  captureRequestScope: () => ({ proxyOrigin: 'http://synthetic', authenticatedPrincipalId: 'a', authEpoch: 1 }),
  isRequestScopeCurrent: () => true,
  subscribeCredentialScope: () => () => {},
}));

const html = (label: string) => `這是成品 ${label}\n\n\`\`\`html\n<p>${label}</p>\n\`\`\``;

/** user／assistant 交替的一條線；assistant 的 id 是 a1、a2…，內容是 html(標籤)。 */
function history(labels: string[]): TreeHistory {
  const messages: TreeHistory['messages'] = {};
  let parent: string | null = null;
  labels.forEach((label, i) => {
    const u = `u${i + 1}`;
    const a = `a${i + 1}`;
    messages[u] = { id: u, parentId: parent, role: 'user', content: `問 ${label}`, childrenIds: [a], timestamp: i };
    if (parent) messages[parent].childrenIds = [u];
    messages[a] = { id: a, parentId: u, role: 'assistant', content: html(label), childrenIds: [], timestamp: i };
    parent = a;
  });
  return { messages, currentId: parent } as TreeHistory;
}

const state = () => useArtifacts.getState();
const current = () => state().artifacts.find((a) => a.id === state().currentArtifactId);
const position = () => {
  const { artifacts, currentArtifactId } = state();
  return `${artifacts.findIndex((a) => a.id === currentArtifactId) + 1} / ${artifacts.length}`;
};

beforeEach(() => {
  useArtifacts.setState({ artifacts: [], currentArtifactId: null, pendingSelection: null });
});

describe('成品清單的順序與選取（store）', () => {
  it('新的成品加在最後，並選它', () => {
    state().addArtifact({ title: 'A', type: 'web', content: '<p>A</p>' });
    state().addArtifact({ title: 'B', type: 'web', content: '<p>B</p>' });
    expect(state().artifacts.map((a) => a.title)).toEqual(['A', 'B']);
    expect(current()?.title).toBe('B');
  });

  it('重新載入時沒有選過就選最新的', () => {
    state().loadArtifacts([
      { title: 'A', type: 'web', content: 'a', nodeId: 'a1' },
      { title: 'B', type: 'web', content: 'b', nodeId: 'a2' },
    ]);
    expect(current()?.title).toBe('B');
  });

  it('重新載入時原本選的還在就保留', () => {
    const list = [
      { title: 'A', type: 'web' as const, content: 'a', nodeId: 'a1' },
      { title: 'B', type: 'web' as const, content: 'b', nodeId: 'a2' },
      { title: 'C', type: 'web' as const, content: 'c', nodeId: 'a3' },
    ];
    state().loadArtifacts(list);
    state().setCurrentArtifact(state().artifacts[1].id);
    state().loadArtifacts(list);
    expect(current()?.title).toBe('B');
  });

  it('同樣內容但來自別則回覆，不算原本選的那個', () => {
    state().loadArtifacts([{ title: 'A', type: 'web', content: 'same', nodeId: 'a1' }]);
    state().loadArtifacts([
      { title: 'X', type: 'web', content: 'x', nodeId: 'b1' },
      { title: 'A', type: 'web', content: 'same', nodeId: 'b2' },
      { title: 'Y', type: 'web', content: 'y', nodeId: 'b3' },
    ]);
    expect(current()?.title).toBe('Y');
  });

  it('回覆結束指定的成品優先；還沒出現就先留著，出現才選', () => {
    state().loadArtifacts([{ title: 'A', type: 'web', content: 'a', nodeId: 'a1' }]);
    state().selectWhenLoaded({ type: 'web', content: 'new' });
    state().loadArtifacts([{ title: 'A', type: 'web', content: 'a', nodeId: 'a1' }]);
    expect(current()?.title).toBe('A');
    expect(state().pendingSelection).not.toBeNull();
    state().loadArtifacts([
      { title: 'A', type: 'web', content: 'a', nodeId: 'a1' },
      { title: 'N', type: 'web', content: 'new', nodeId: 'a2' },
    ]);
    expect(current()?.title).toBe('N');
    expect(state().pendingSelection).toBeNull();
  });

  it('清空時一併清掉待選的', () => {
    state().selectWhenLoaded({ type: 'web', content: 'new' });
    state().clearArtifacts();
    expect(state().pendingSelection).toBeNull();
  });
});

describe('成品清單的順序與選取（擷取＋store）', () => {
  it('由舊到新排、每個記著來源回覆，沒選過時停在最新的「3 / 3」', () => {
    renderHook(() => useArtifactExtractor('s1', false, history(['一', '二', '三'])));
    expect(state().artifacts.map((a) => a.nodeId)).toEqual(['a1', 'a2', 'a3']);
    expect(position()).toBe('3 / 3');
  });

  it('兩則回覆的成品一字不差也各留一個，各自記著自己的回覆', () => {
    renderHook(() => useArtifactExtractor('s1', false, history(['同', '同'])));
    expect(state().artifacts.map((a) => a.nodeId)).toEqual(['a1', 'a2']);
  });

  it('回覆結束後停在這則回覆的成品，不跳回最舊的', () => {
    const before = history(['一', '二']);
    const { result, rerender } = renderHook(
      ({ sending, tree }) => useArtifactExtractor('s1', sending, tree),
      { initialProps: { sending: false, tree: before } },
    );
    state().setCurrentArtifact(state().artifacts[0].id);
    rerender({ sending: true, tree: before });
    act(() => result.current.processStreamChunk(html('三')));
    expect(position()).toBe('3 / 3');
    act(() => result.current.finalizeStream(html('三')));
    // 串流剛結束時歷史還是舊的，接著才換成含這則回覆的完整歷史（ChatProvider 回填 staticHistory）
    rerender({ sending: false, tree: before });
    rerender({ sending: false, tree: history(['一', '二', '三']) });
    expect(current()?.nodeId).toBe('a3');
    expect(position()).toBe('3 / 3');
  });

  it('沒有回覆結束時的重新擷取（例如別處存檔）保留使用者選的', () => {
    const tree = history(['一', '二', '三']);
    const { rerender } = renderHook(({ t }) => useArtifactExtractor('s1', false, t), { initialProps: { t: tree } });
    state().setCurrentArtifact(state().artifacts[1].id);
    rerender({ t: { ...tree } });
    expect(position()).toBe('2 / 3');
  });
});
