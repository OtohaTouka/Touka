/**
 * ADR-0357：重新產生沿用原本那則 user 訊息；這則怎麼來的（打字、改了哪一則）照實送給後端。
 * 骨架同 hookBlocked。
 */
import React from 'react';
import { act, renderHook } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { Session } from '@/lib/types';
import type { TreeHistory } from '@/lib/tree_history';
import type { StartStreamParams } from '../StreamRegistryProvider';

type Updater = (current: Session) => Session;

const h = vi.hoisted(() => ({
  sessions: [] as Session[], wire: vi.fn(), hookNotice: vi.fn(), stopNotice: vi.fn(), oldHomeNotice: vi.fn(), complete: vi.fn(), onHookBlocked: vi.fn(),
  scope: { proxyOrigin: 'http://x', authenticatedPrincipalId: 'a', authEpoch: 1 },
  userSave: null as unknown,
}));
vi.mock('../SessionListProvider', () => ({ useSessionList: () => ({
  sessions: h.sessions,
  getSession: (id: string) => h.sessions.find(session => session.id === id),
  updateSession: async (id: string, update: Updater) => {
    h.sessions = h.sessions.map(session => (session.id === id ? update(session) : session));
    return h.userSave ?? { status: 'saved', representation: 'full', revision: 'user' };
  },
  beginProducer: () => ({ sessionId: 's1', scope: h.scope, generation: 0 }),
  completeProducer: async (_producer: unknown, update: Updater, terminal: unknown, generation: unknown) => {
    h.complete(update, terminal, generation);
    return { status: 'unknown', error_code: 1302 };
  },
  prepareResume: vi.fn(), getPersistence: () => ({ status: 'unknown', error_code: 1307 }),
}) }));
vi.mock('../DebugProvider', () => ({ useDebug: () => ({ registerSimHandlers: vi.fn() }) }));
vi.mock('../../connections', () => ({
  fetchChatStream: h.wire, fetchTouka: async () => ({ ok: true, json: async () => ({ streams: [] }) }),
  resumeChatStream: vi.fn(), captureRequestScope: () => h.scope, isRequestScopeCurrent: (s: unknown) => s === h.scope,
}));
vi.mock('@/hooks/useArtifacts', () => ({ useArtifacts: { getState: () => ({}) } }));
vi.mock('@/hooks/useAgentBrainNotice', () => ({ useAgentBrainNotice: () => () => false }));
vi.mock('@/hooks/useHookBlockNotice', () => ({ useHookBlockNotice: () => h.hookNotice }));
vi.mock('@/hooks/usePromptStoppedNotice', () => ({ usePromptStoppedNotice: () => h.stopNotice }));
vi.mock('@/hooks/useOldHomeNotice', () => ({ useOldHomeNotice: () => h.oldHomeNotice }));
vi.mock('@/lib/error_handler', () => ({ logSSOTError: vi.fn(), errorMsg: (code: string) => code }));
vi.mock('sonner', () => ({ toast: { error: vi.fn(), warning: vi.fn() } }));

import { StreamRegistryProvider, useStreamRegistry } from '../StreamRegistryProvider';

const node = (id: string, parentId: string | null, role: 'user' | 'assistant', childrenIds: string[], content = id) =>
  ({ id, parentId, childrenIds, role, content });
const tree = (): TreeHistory => ({
  messages: { u1: node('u1', null, 'user', ['a1']), a1: node('a1', 'u1', 'assistant', []) }, currentId: 'a1',
});
const params = (source: Partial<StartStreamParams>): StartStreamParams => ({
  sessionId: 's1', baseTree: tree(), userText: 'u1', resolvedInput: '展開過的 u1',
  attachment: null, parentId: null, model: 'synthetic', protocol: 'openai', proxyUrl: 'http://x',
  authLevel: 'Manual', activeSkills: [], ...source,
});
const wrapper = ({ children }: { children: React.ReactNode }) => <StreamRegistryProvider>{children}</StreamRegistryProvider>;

async function start(source: Partial<StartStreamParams>) {
  const { result } = renderHook(() => useStreamRegistry(), { wrapper });
  await act(async () => { await result.current.startStream(params(source)); });
  const [messages, options] = h.wire.mock.calls[0];
  return { registry: result, messages, persistence: options.ui_persistence, saved: h.sessions[0].messages as TreeHistory };
}

beforeEach(() => {
  vi.clearAllMocks();
  h.sessions = [{ id: 's1', title: 't', messages: tree(), updatedAt: 1 }] as unknown as Session[];
  h.wire.mockResolvedValue(undefined);
  h.stopNotice.mockReturnValue(false);
  h.oldHomeNotice.mockReturnValue(false);
  h.hookNotice.mockReturnValue(false);
  h.userSave = null;
});

describe('重新產生沿用原本那則（ADR-0357）', () => {
  it('不建新的 user 節點；這一輪接在原本那則，送出去的字用展開過的', async () => {
    const { messages, persistence, saved } = await start({ reuseUserId: 'u1' });
    expect(Object.keys(saved.messages)).toEqual(['u1', 'a1']);
    expect(saved.currentId).toBe('u1');
    expect(persistence).toMatchObject({ mode: 'persistent', user_parent_id: 'u1', typed: false });
    expect(persistence).not.toHaveProperty('edited_from');
    expect(messages).toEqual([{ role: 'user', content: '展開過的 u1' }]);
  });

  it('那則已經不在：不送出', async () => {
    const { result } = renderHook(() => useStreamRegistry(), { wrapper });
    let started: boolean | undefined;
    await act(async () => { started = await result.current.startStream(params({ reuseUserId: 'gone' })); });
    expect(started).toBe(false);
    expect(h.wire).not.toHaveBeenCalled();
  });

  it('被 hook 擋下：只拿掉新的空回覆，回到原本的回覆', async () => {
    h.hookNotice.mockReturnValue(true);
    await start({ reuseUserId: 'u1' });
    await act(async () => { await h.wire.mock.calls[0][4](new Error('blocked')); });
    const [update] = h.complete.mock.calls[0] as [Updater];
    expect(update(h.sessions[0]).messages).toEqual(tree());
  });
});

describe('用 @檔案 提到的檔記在存檔的那一則（ADR-0363 PR 6）', () => {
  it('打字送出與重新產生都記', async () => {
    const typed = await start({ typed: true, userText: '照 @a.md 做', mentionedFiles: ['a.md'], parentId: 'a1' });
    expect(typed.saved.messages[typed.persistence.user_parent_id].mentionedFiles).toEqual(['a.md']);
    h.wire.mockClear();
    const again = await start({ reuseUserId: 'u1', mentionedFiles: ['b.md'] });
    expect(again.saved.messages.u1.mentionedFiles).toEqual(['b.md']);
  });
});

describe('這則怎麼來的送給後端（ADR-0357）', () => {
  it('打字送出：typed', async () => {
    const { persistence, saved } = await start({ typed: true, userText: '新的一句', parentId: 'a1' });
    expect(persistence).toMatchObject({ typed: true });
    expect(saved.messages[persistence.user_parent_id].content).toBe('新的一句');
  });

  it('改了哪一則：edited_from，不標 typed', async () => {
    const { persistence } = await start({ editedFrom: { id: 'u1', text: 'u1' }, userText: '改過', parentId: null });
    expect(persistence).toMatchObject({ typed: false, edited_from: 'u1' });
  });

  it('打開編輯框時看到的不是現在那則的字：不說改了哪一則', async () => {
    const { persistence } = await start({ editedFrom: { id: 'u1', text: '別人換過的字' }, userText: '改過', parentId: null });
    expect(persistence.typed).toBe(false);
    expect(persistence).not.toHaveProperty('edited_from');
  });

  it('什麼都沒說（點成品框、複製成新的一則）：不標 typed', async () => {
    const { persistence } = await start({ origin: 'touch', parentId: 'a1' });
    expect(persistence.typed).toBe(false);
  });

  it('無痕：不帶這兩欄（後端不收）', async () => {
    const { persistence } = await start({ typed: true, incognito: true, parentId: 'a1' });
    expect(Object.keys(persistence).sort()).toEqual(['assistant_node_id', 'mode', 'user_parent_id']);
  });
});
