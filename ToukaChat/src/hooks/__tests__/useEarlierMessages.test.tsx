/**
 * 往上滑時跟後端拿剪掉的部分（ADR-0302 修訂）：什麼時候問、什麼時候不問、拿不到時、
 * 換對話／換帳號後才回來的丟掉、開著的對話剛好被剪。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { useLayoutEffect } from 'react';
import { act, renderHook } from '@testing-library/react';
import { getLinearMessages, type MessageNode, type TreeHistory } from '@/lib/tree_history';
import { useEarlierMessages } from '../useEarlierMessages';

const { fetchTouka, logSSOTError, scope } = vi.hoisted(() => ({
  fetchTouka: vi.fn(), logSSOTError: vi.fn(),
  scope: { now: { id: 1 } as object | null, listeners: new Set<() => void>() },
}));
vi.mock('@/lib/connections', () => ({
  captureRequestScope: () => scope.now, fetchTouka,
  isRequestScopeCurrent: (seen: unknown) => seen !== null && seen === scope.now,
  subscribeCredentialScope: (listener: () => void) => {
    scope.listeners.add(listener);
    return () => { scope.listeners.delete(listener); };
  },
}));
vi.mock('@/lib/error_handler', () => ({ logSSOTError }));

const ids = (from: number, to: number) => Array.from({ length: to - from + 1 }, (_, i) => `n${from + i}`);
function chain(names: string[]): TreeHistory {
  const messages: Record<string, MessageNode> = {};
  names.forEach((id, i) => {
    messages[id] = {
      id, role: i % 2 ? 'assistant' : 'user', content: id, parentId: names[i - 1] ?? null,
      childrenIds: names[i + 1] ? [names[i + 1]] : [],
    };
  });
  return { messages, currentId: names.at(-1) ?? null };
}
const reply = (status: number, body: unknown = {}) => new Response(JSON.stringify(body), { status });
const page = (names: string[], more: boolean) => (
  { messages: names.map(id => ({ node: { id, role: 'user', content: `old ${id}` }, whole: true })), more }
);

/** 每個請求掛著，由測試決定何時回、回什麼。 */
let waiting: { path: string; answer: (response: Response | Error) => Promise<void> }[] = [];
const asked = () => waiting.map(call => decodeURIComponent(call.path));
const PATH = '/v1/ui/sessions/s 1/earlier-messages?before=';

interface Props { sessionId: string; tree: TreeHistory }
function mount(props: Props) {
  const view = renderHook(({ sessionId, tree }: Props) => useEarlierMessages(sessionId, tree, getLinearMessages(tree)), { initialProps: props });
  const now = () => view.result.current;
  return {
    ...view, now,
    shown: () => now().items.map(node => node.id),
    to: (next: Partial<Props>) => { props = { ...props, ...next }; view.rerender(props); },
    /** 畫面最上面看得到的是清單的第幾則。 */
    top: (index: number) => act(() => now().onRangeChanged({ startIndex: now().firstItemIndex + index })),
  };
}

describe('useEarlierMessages', () => {
  beforeEach(() => {
    waiting = [];
    scope.now = { id: 1 };
    scope.listeners.clear();
    logSSOTError.mockReset();
    fetchTouka.mockReset();
    fetchTouka.mockImplementation((_origin: string, path: string) => new Promise((done, fail) => {
      waiting.push({ path, answer: response => act(async () => {
        if (response instanceof Error) fail(response); else done(response);
      }) });
    }));
  });
  afterEach(() => { vi.restoreAllMocks(); });

  it('不是家：滑到頂端也不問', () => {
    const hook = mount({ sessionId: '', tree: chain(ids(6, 9)) });
    hook.top(0);
    expect(asked()).toEqual([]);
    expect(hook.shown()).toEqual(ids(6, 9));
    expect(scope.listeners.size).toBe(0);
  });

  it('離頂端 5 則以內才問，同時只問一次；拿到就放進去', async () => {
    const hook = mount({ sessionId: 's 1', tree: chain(ids(20, 39)) });
    hook.top(5);
    expect(asked()).toEqual([]);
    hook.top(4);
    hook.top(3);
    hook.top(0);
    expect(asked()).toEqual([`${PATH}n20`]);
    expect(fetchTouka.mock.calls[0][2]).toMatchObject({ cache: 'no-store', requestScope: scope.now });
    const before = hook.now().firstItemIndex;
    await waiting[0].answer(reply(200, page(ids(10, 19), true)));
    expect(hook.shown()).toEqual(ids(10, 39));
    expect(hook.now().firstItemIndex).toBe(before - 10);
    expect(hook.now().loaded).toBe(10);
    expect(asked()).toHaveLength(1); // 畫面還停在原來那則，離新的頂端 10 則
    hook.top(4);
    expect(asked().at(-1)).toBe(`${PATH}n10`);
    await waiting[1].answer(reply(200, page(ids(0, 9), false)));
    hook.top(0);
    expect(asked()).toHaveLength(2); // 沒有了就不再問
    expect(hook.shown()).toEqual(ids(0, 39));
  });

  it('一頁只有兩則（圖片太大）、還在頂端附近：接著再拿', async () => {
    const hook = mount({ sessionId: 's 1', tree: chain(ids(10, 19)) });
    hook.top(0);
    await waiting[0].answer(reply(200, page(ids(8, 9), true)));
    expect(asked()).toEqual([`${PATH}n10`, `${PATH}n8`]);
  });

  it('整頁都是畫面上已經有的：接著問更舊的，不會停住也不會一直問同一頁', async () => {
    const hook = mount({ sessionId: 's 1', tree: chain(ids(10, 19)) });
    hook.top(0);
    await waiting[0].answer(reply(200, page(ids(12, 15), true)));
    expect(asked().at(-1)).toBe(`${PATH}n12`);
    await waiting[1].answer(reply(200, page(ids(5, 11), false)));
    expect(asked()).toHaveLength(2);
    expect(hook.shown()).toEqual(ids(5, 19));
  });

  it.each([
    ['讀不到', () => reply(500)], ['還原還沒收尾', () => reply(409)], ['沒有權限', () => reply(403)],
    ['斷線', () => new TypeError('Failed to fetch')], ['回來的不是 JSON', () => new Response('<html>')],
  ])('%s：說拿不到、不會自己一直試，按了才再問同一頁', async (_name, answer) => {
    const hook = mount({ sessionId: 's 1', tree: chain(ids(10, 19)) });
    hook.top(0);
    await waiting[0].answer(answer());
    expect(hook.now().failed).toBe(true);
    expect(logSSOTError).toHaveBeenCalledTimes(1);
    hook.top(1);
    expect(asked()).toHaveLength(1);
    act(() => hook.now().retry());
    expect(hook.now().failed).toBe(false);
    expect(asked()).toEqual([`${PATH}n10`, `${PATH}n10`]);
    await waiting[1].answer(reply(200, page(ids(5, 9), false)));
    expect(hook.shown()).toEqual(ids(5, 19));
  });

  it('拿不到之後往下滑：提示收起來，下次滑到頂端再試', async () => {
    const hook = mount({ sessionId: 's 1', tree: chain(ids(10, 39)) });
    hook.top(0);
    await waiting[0].answer(reply(500));
    hook.top(12);
    expect(hook.now().failed).toBe(false);
    expect(asked()).toHaveLength(1);
    hook.top(2);
    expect(asked()).toHaveLength(2);
  });

  it('空的對話不問（剛設成家、第一則還沒送）', () => {
    const hook = mount({ sessionId: 's 1', tree: chain([]) });
    hook.top(0);
    expect(asked()).toEqual([]);
  });

  it('換到別段對話：清掉，之前問的回來也不放進去', async () => {
    const hook = mount({ sessionId: 's 1', tree: chain(ids(10, 19)) });
    hook.top(0);
    await waiting[0].answer(reply(200, page(ids(5, 9), true)));
    hook.top(0);
    hook.to({ sessionId: 's2', tree: chain(['x1', 'x2']) });
    expect(hook.shown()).toEqual(['x1', 'x2']);
    await waiting[1].answer(reply(200, page(ids(0, 4), false)));
    expect(hook.shown()).toEqual(['x1', 'x2']);
    hook.to({ sessionId: '', tree: chain(['y1']) });
    expect(hook.shown()).toEqual(['y1']);
  });

  it('換到的那段家對話第一則剛好同一個編號：上一段的回來也不混進去', async () => {
    const hook = mount({ sessionId: 's 1', tree: chain(ids(10, 19)) });
    hook.top(0);
    hook.to({ sessionId: 's2', tree: chain(ids(10, 12)) });
    expect(asked()).toEqual([`${PATH}n10`, '/v1/ui/sessions/s2/earlier-messages?before=n10']);
    await waiting[0].answer(reply(200, page(ids(5, 9), false)));
    expect(hook.shown()).toEqual(ids(10, 12));
    await waiting[1].answer(reply(200, page(['s2-old'], false)));
    expect(hook.shown()).toEqual(['s2-old', ...ids(10, 12)]);
  });

  it('換過帳號才回來的不放進去；畫面上較早的也清掉', async () => {
    const hook = mount({ sessionId: 's 1', tree: chain(ids(10, 19)) });
    hook.top(0);
    await waiting[0].answer(reply(200, page(ids(5, 9), true)));
    expect(hook.shown()).toEqual(ids(5, 19));
    hook.top(0);
    scope.now = { id: 2 };
    act(() => scope.listeners.forEach(listener => listener()));
    expect(hook.shown()).toEqual(ids(10, 19));
    await waiting[1].answer(reply(200, page(ids(0, 4), false)));
    expect(hook.shown()).toEqual(ids(10, 19));
    expect(hook.now().failed).toBe(false);
  });

  it('換過帳號才失敗、或才讀完內容的：不算在新的帳號上（兩邊要問的剛好是同一頁）', async () => {
    const hook = mount({ sessionId: 's 1', tree: chain(ids(10, 19)) });
    const change = (id: number) => { scope.now = { id }; act(() => scope.listeners.forEach(listener => listener())); };
    hook.top(0);
    change(2);
    await waiting[0].answer(new Error('offline'));
    expect(hook.now().failed).toBe(false);

    hook.top(0);
    expect(asked()).toEqual([`${PATH}n10`, `${PATH}n10`]);
    let finish!: (body: unknown) => void;
    await waiting[1].answer({ ok: true, json: () => new Promise(done => { finish = done; }) } as Response);
    change(3);
    await act(async () => { finish(page(ids(5, 9), true)); });
    expect(hook.shown()).toEqual(ids(10, 19));
  });

  it('一般對話切掉前面的：切掉的不留在畫面上', () => {
    const hook = mount({ sessionId: '', tree: chain(ids(10, 19)) });
    hook.to({ tree: chain(ids(15, 19)) });
    expect(hook.shown()).toEqual(ids(15, 19));
    expect(hook.now().pastAt(hook.now().firstItemIndex)).toBeUndefined();
  });

  it('問到一半剛好被剪：剪掉的移到上面，回來的那一頁照樣接得上，一則不少', async () => {
    const hook = mount({ sessionId: 's 1', tree: chain(ids(10, 19)) });
    hook.top(0);
    hook.to({ tree: chain(ids(16, 21)) });
    expect(hook.shown()).toEqual(ids(10, 21));
    await waiting[0].answer(reply(200, page(ids(4, 9), false)));
    expect(hook.shown()).toEqual(ids(4, 21));
  });

  it('分頁放很久、中間剪了兩次以上：舊的那一頁不用，從現在的第一則重新往上拿', async () => {
    const hook = mount({ sessionId: 's 1', tree: chain(ids(10, 19)) });
    hook.top(0);
    hook.to({ tree: chain(ids(40, 49)) });
    expect(hook.shown()).toEqual(ids(40, 49));
    await waiting[0].answer(reply(200, page(ids(0, 9), false)));
    expect(hook.shown()).toEqual(ids(40, 49)); // 放進去的話 n10～n39 就無聲少了
    hook.top(0);
    expect(asked().at(-1)).toBe(`${PATH}n40`);
  });

  it('同一次更新就接好：真的畫出來的每一次都沒有少一段', () => {
    const drawn: string[][] = [];
    const { rerender } = renderHook(({ tree }: { tree: TreeHistory }) => {
      const { items } = useEarlierMessages('s 1', tree, getLinearMessages(tree));
      useLayoutEffect(() => { drawn.push(items.map(node => node.id)); });
    }, { initialProps: { tree: chain(ids(0, 9)) } });
    rerender({ tree: chain(ids(6, 9)) });
    expect(drawn).toEqual([ids(0, 9), ids(0, 9)]);
  });
});
