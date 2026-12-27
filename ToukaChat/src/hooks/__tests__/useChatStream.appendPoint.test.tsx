/**
 * ADR-0357：重新產生沿用原本那則之後，`currentId` 會停在已經有回覆的 user 訊息上（刪掉新回覆、開始前失敗）。
 * 下一則要接在畫面上的最後一則，不然看得到的回覆會從對話裡消失、也不會送給模型。
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { renderHook, act } from '@testing-library/react';
import { useChatStream } from '../useChatStream';
import { lastVisibleId, type MessageNode, type TreeHistory } from '@/lib/tree_history';
import type { Session } from '@/lib/types';
import type { StartStreamParams } from '@/lib/providers/StreamRegistryProvider';

const h = vi.hoisted(() => ({ startStream: vi.fn<(params: StartStreamParams) => Promise<boolean>>(), sessions: [] as Session[] }));
vi.mock('@/lib/providers/ModelProvider', () => ({ useModels: () => ({ selectedModel: 'Soul' }) }));
vi.mock('@/lib/providers/SessionListProvider', () => ({ useSessionList: () => ({
  sessions: h.sessions, getSession: () => h.sessions[0], setSessions: vi.fn(),
  syncSession: vi.fn(async () => ({ status: 'saved', representation: 'full', revision: 'r' })),
  updateSession: vi.fn(async () => ({ status: 'saved', representation: 'full', revision: 'r' })),
}) }));
vi.mock('@/lib/providers/DebugProvider', () => ({ useDebug: () => ({ setLastRequestPayload: vi.fn(), setIsSimulationMode: vi.fn() }) }));
vi.mock('@/lib/providers/StreamRegistryProvider', () => ({ useStreamRegistry: () => ({ startStream: h.startStream, stopStream: vi.fn() }) }));
vi.mock('@/lib/mentions', () => ({ resolveMentions: async (text: string) => ({ text, notAttached: [] }) }));
vi.mock('@/lib/connections', () => ({ getActiveConnection: () => ({}), getActiveProxyUrl: () => 'http://x',
  captureRequestScope: () => ({}), isRequestScopeCurrent: () => true }));

const node = (id: string, parentId: string | null, role: MessageNode['role'], childrenIds: string[]): MessageNode =>
  ({ id, parentId, childrenIds, role, content: id });
const tree = (currentId: string | null): TreeHistory => ({
  messages: { u1: node('u1', null, 'user', ['a1']), a1: node('a1', 'u1', 'assistant', []) }, currentId,
});

async function parentOfNext(saved: TreeHistory, override?: string | null, staticHistory = saved) {
  h.sessions = [{ id: 's1', title: 's1', messages: saved, updatedAt: 1, agent_id: 'Soul' }];
  const { result } = renderHook(() => useChatStream({
    staticHistory, activeSessionId: 's1', setActiveSessionId: vi.fn(), enqueueInstall: vi.fn(), enqueueAsk: vi.fn(),
  }));
  await act(async () => { await result.current.handleSendStream('下一則', null, override); });
  return h.startStream.mock.calls[0][0].parentId;
}

describe('下一則接在哪裡', () => {
  beforeEach(() => { h.startStream.mockReset().mockResolvedValue(true); });

  it.each([['a1', 'a1'], ['u1', 'a1']])('currentId 在 %s：接在 %s', async (currentId, expected) => {
    expect(await parentOfNext(tree(currentId))).toBe(expected);
  });

  it('心跳或別的視窗寫進清單的訊息：接在它後面，不是接在換對話時記下的舊樹', async () => {
    const opened = tree('a1');
    const saved = { messages: { ...opened.messages, a1: node('a1', 'u1', 'assistant', ['hb']), hb: node('hb', 'a1', 'assistant', []) }, currentId: 'hb' };
    expect(await parentOfNext(saved, undefined, opened)).toBe('hb');
  });

  it('還沒有訊息的對話：沒有上一則', async () => {
    expect(await parentOfNext({ messages: {}, currentId: null })).toBeNull();
  });

  it('有指定接在哪裡就照指定的', async () => {
    expect(await parentOfNext(tree('a1'), 'u1')).toBe('u1');
  });

  it('還沒有回覆的訊息：就是它自己', () => {
    expect(lastVisibleId({ messages: { u1: node('u1', null, 'user', []) }, currentId: 'u1' })).toBe('u1');
  });

  it('「繼續」的提示懸空時直接打字：接在被打斷那則底下，不是接在提示底下（ADR-0367）', async () => {
    const opened = tree('a1');
    const saved: TreeHistory = {
      messages: {
        ...opened.messages,
        a1: { ...node('a1', 'u1', 'assistant', ['p']), interrupted: true, generationFailed: true },
        p: { ...node('p', 'a1', 'user', []), name: 'System', origin: 'continue' },
      },
      currentId: 'p',
    };
    expect(await parentOfNext(saved)).toBe('a1');
  });
});

describe('這一輪用哪個靈魂', () => {
  beforeEach(() => { h.startStream.mockReset().mockResolvedValue(true); });

  async function sent(source?: Parameters<ReturnType<typeof useChatStream>['handleSendStream']>[5]) {
    h.sessions = [{ id: 's1', title: 's1', messages: tree('a1'), updatedAt: 1, agent_id: 'Soul' }];
    const { result } = renderHook(() => useChatStream({
      staticHistory: tree('a1'), activeSessionId: 's1', setActiveSessionId: vi.fn(), enqueueInstall: vi.fn(), enqueueAsk: vi.fn(),
    }));
    await act(async () => { await result.current.handleSendStream('下一則', null, undefined, undefined, undefined, source); });
    return h.startStream.mock.calls[0][0];
  }

  it('沒指定就照模型選單', async () => {
    expect((await sent()).model).toBe('Soul');
  });

  it('指定了就用指定的（「繼續」用對話綁的靈魂，ADR-0367），其餘來源照帶', async () => {
    const params = await sent({ model: 'BoundSoul', reuseUserId: 'u1', origin: 'continue' });
    expect(params.model).toBe('BoundSoul');
    expect(params).toMatchObject({ reuseUserId: 'u1', origin: 'continue' });
  });
});
