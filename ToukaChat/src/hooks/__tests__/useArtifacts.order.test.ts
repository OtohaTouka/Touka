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

  it('回覆結束指定的成品要對到來源回覆：別則回覆一字不差的不算', () => {
    state().selectWhenLoaded({ type: 'web', content: 'same', nodeId: 'a1' });
    state().loadArtifacts([
      { title: 'A', type: 'web', content: 'same', nodeId: 'a1' },
      { title: 'B', type: 'web', content: 'same', nodeId: 'a2' },
    ]);
    expect(current()?.nodeId).toBe('a1');
  });

  it('重新載入同一批成品沿用原本的編號；什麼都沒變就不通知畫面', () => {
    const list = [
      { title: 'A', type: 'web' as const, content: 'a', nodeId: 'a1' },
      { title: 'B', type: 'web' as const, content: 'b', nodeId: 'a2' },
    ];
    state().loadArtifacts(list);
    const before = state();
    const ids = before.artifacts.map((a) => a.id);
    let notified = 0;
    const unsubscribe = useArtifacts.subscribe(() => { notified += 1; });
    state().loadArtifacts(list.map((a) => ({ ...a })));
    unsubscribe();
    expect(state().artifacts.map((a) => a.id)).toEqual(ids);
    expect(state()).toBe(before);
    expect(notified).toBe(0);
  });

  it('多了新成品時舊的沿用編號、新的拿新編號；串流中加的（沒有來源回覆）不沿用', () => {
    state().addArtifact({ title: 'S', type: 'web', content: 'b' });
    const streamed = state().artifacts[0].id;
    state().loadArtifacts([{ title: 'A', type: 'web', content: 'a', nodeId: 'a1' }]);
    const first = state().artifacts[0].id;
    state().loadArtifacts([
      { title: 'A', type: 'web', content: 'a', nodeId: 'a1' },
      { title: 'B', type: 'web', content: 'b', nodeId: 'a2' },
    ]);
    expect(state().artifacts[0].id).toBe(first);
    expect([first, streamed]).not.toContain(state().artifacts[1].id);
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

  it('回覆結束的實際順序（完整歷史→結束→完整歷史）：每一步選的都在清單裡，最後停在這則回覆', () => {
    const before = history(['一', '二']);
    const after = () => history(['一', '二', '三']);
    const { result, rerender } = renderHook(
      ({ sending, tree }) => useArtifactExtractor('s1', sending, tree),
      { initialProps: { sending: false, tree: before } },
    );
    const inList = () => state().artifacts.some((a) => a.id === state().currentArtifactId);
    state().setCurrentArtifact(state().artifacts[0].id);
    rerender({ sending: true, tree: before });
    act(() => result.current.processStreamChunk(html('三')));
    // ChatProvider：entry 消失那次重畫先照完整歷史重新擷取，接著才 finalize，再回填一次
    rerender({ sending: false, tree: after() });
    expect(inList()).toBe(true);
    act(() => result.current.finalizeStream(html('三'), 'a3'));
    expect(inList()).toBe(true);
    expect(current()?.nodeId).toBe('a3');
    rerender({ sending: false, tree: after() });
    expect(current()?.nodeId).toBe('a3');
    expect(position()).toBe('3 / 3');
  });

  it('清單被重新擷取換掉後才到的串流內容：不重加、不選失效的編號', () => {
    const before = history(['一', '二']);
    const { result, rerender } = renderHook(
      ({ sending, tree }) => useArtifactExtractor('s1', sending, tree),
      { initialProps: { sending: false, tree: before } },
    );
    rerender({ sending: true, tree: before });
    act(() => result.current.processStreamChunk(html('三')));
    rerender({ sending: false, tree: history(['一', '二', '三']) });
    act(() => result.current.processStreamChunk(html('三')));
    expect(state().artifacts).toHaveLength(3);
    expect(state().artifacts.some((a) => a.id === state().currentArtifactId)).toBe(true);
  });

  it('打字等重畫造成的重新擷取不換編號（預覽框不重掛）', () => {
    const { rerender } = renderHook(({ t }) => useArtifactExtractor('s1', false, t), { initialProps: { t: history(['一', '二']) } });
    const ids = state().artifacts.map((a) => a.id);
    rerender({ t: history(['一', '二']) });
    expect(state().artifacts.map((a) => a.id)).toEqual(ids);
  });

  it('換對話時，上一段對話等著要選的成品作廢', () => {
    const { rerender } = renderHook(({ s }) => useArtifactExtractor(s, false, history(['一'])), { initialProps: { s: 's1' } });
    act(() => state().selectWhenLoaded({ type: 'web', content: 'x', nodeId: 'zz' }));
    expect(state().pendingSelection).not.toBeNull();
    rerender({ s: 's2' });
    expect(state().pendingSelection).toBeNull();
  });

  it('串流中換到另一段也在串流的對話：不拿上一段記的 id 改上一段的成品', () => {
    const { result, rerender } = renderHook(
      ({ s }) => useArtifactExtractor(s, true, history(['一'])),
      { initialProps: { s: 's1' } },
    );
    act(() => result.current.processStreamChunk(html('甲')));
    const first = state().artifacts[0];
    rerender({ s: 's2' });
    act(() => result.current.processStreamChunk(html('乙')));
    expect(state().artifacts.find((a) => a.id === first.id)?.content).toBe(first.content);
    expect(state().artifacts).toHaveLength(2);
  });

  it('沒有回覆結束時的重新擷取（例如別處存檔）保留使用者選的', () => {
    const tree = history(['一', '二', '三']);
    const { rerender } = renderHook(({ t }) => useArtifactExtractor('s1', false, t), { initialProps: { t: tree } });
    state().setCurrentArtifact(state().artifacts[1].id);
    rerender({ t: { ...tree } });
    expect(position()).toBe('2 / 3');
  });
});

// avatar-plan B1（ADR-0348 修訂）：成品記著自己的對話
describe('成品記著自己的對話', () => {
  it('節點、種類、內容都相同但對話不同：不算同一個成品（id 換、不保留選取）', () => {
    state().loadArtifacts([{ title: 'A', type: 'web', content: 'same', nodeId: 'n1', sessionId: 's1' }]);
    const before = state().artifacts[0].id;
    state().loadArtifacts([{ title: 'A', type: 'web', content: 'same', nodeId: 'n1', sessionId: 's2' }]);
    expect(state().artifacts[0].id).not.toBe(before);
    expect(state().artifacts[0].sessionId).toBe('s2');
  });

  it('同一段對話照舊沿用 id；指定要選的鍵沒帶對話時當萬用', () => {
    state().loadArtifacts([{ title: 'A', type: 'web', content: 'a', nodeId: 'n1', sessionId: 's1' }]);
    const before = state().artifacts[0].id;
    state().selectWhenLoaded({ type: 'web', content: 'b', nodeId: 'n2' });
    state().loadArtifacts([
      { title: 'A', type: 'web', content: 'a', nodeId: 'n1', sessionId: 's1' },
      { title: 'B', type: 'web', content: 'b', nodeId: 'n2', sessionId: 's1' },
    ]);
    expect(state().artifacts[0].id).toBe(before);
    expect(current()?.title).toBe('B');
  });

  it('擷取時帶上目前的對話：重新擷取與串流中加的都有', () => {
    const { rerender } = renderHook(({ id, sending, t }) => useArtifactExtractor(id, sending, t),
      { initialProps: { id: 's1', sending: false, t: history(['A']) } });
    expect(state().artifacts.map((a) => a.sessionId)).toEqual(['s1']);
    rerender({ id: 's2', sending: true, t: history(['A']) });
    const { result } = renderHook(() => useArtifactExtractor('s2', true, history(['A'])));
    act(() => { result.current.processStreamChunk(html('B')); });
    expect(state().artifacts.at(-1)?.sessionId).toBe('s2');
  });
});
