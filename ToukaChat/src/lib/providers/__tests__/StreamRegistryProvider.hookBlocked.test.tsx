/**
 * ADR-0292：送出時 UserPromptSubmit hook 擋下訊息 → 存回的樹拿掉這一輪（伺服器端之後讀存檔的
 * 地方都看不到它）。後端在送模型前就拒絕、什麼都沒存，所以和沒有文字的完成走同一條存檔路徑
 * （照 revision 存回），並通知呼叫端把文字放回輸入框；其他錯誤照舊不存。
 */
import React from 'react';
import { act, renderHook } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { toast } from 'sonner';
import { ERRORS } from '@/lib/error_codes';
import type { Session } from '@/lib/types';
import type { TreeHistory } from '@/lib/tree_history';
import type { StartStreamParams } from '../StreamRegistryProvider';

type Updater = (current: Session) => Session;

const h = vi.hoisted(() => ({
  sessions: [] as Session[], wire: vi.fn(), hookNotice: vi.fn(), stopNotice: vi.fn(), oldHomeNotice: vi.fn(), complete: vi.fn(), onHookBlocked: vi.fn(),
  scope: { proxyOrigin: 'http://x', authenticatedPrincipalId: 'a', authEpoch: 1 },
  userSave: null as unknown, saveOptions: undefined as unknown,
}));
vi.mock('../SessionListProvider', () => ({ useSessionList: () => ({
  sessions: h.sessions,
  getSession: (id: string) => h.sessions.find(session => session.id === id),
  updateSession: async (id: string, update: Updater, _operation: unknown, options: unknown) => {
    h.saveOptions = options;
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

const params: StartStreamParams = {
  sessionId: 's1', baseTree: { messages: {}, currentId: null }, userText: 'secret', resolvedInput: 'secret',
  attachment: null, parentId: null, model: 'synthetic', protocol: 'openai', proxyUrl: 'http://x',
  authLevel: 'Manual', activeSkills: [], onHookBlocked: h.onHookBlocked,
};
const wrapper = ({ children }: { children: React.ReactNode }) => <StreamRegistryProvider>{children}</StreamRegistryProvider>;

async function savedAfterError(err: unknown) {
  const { result } = renderHook(() => useStreamRegistry(), { wrapper });
  await act(async () => { await result.current.startStream(params); });
  await act(async () => { await h.wire.mock.calls[0][4](err); });
  const [update, terminal, generation] = h.complete.mock.calls[0] as [Updater, unknown, unknown];
  const saved = update(h.sessions[0]);
  return { tree: saved.messages as TreeHistory, title: saved.title, terminal, generation };
}

function userNode(tree: TreeHistory) {
  return Object.values(tree.messages).find(node => node.role === 'user');
}

function assistantNode(tree: TreeHistory) {
  return Object.values(tree.messages).find(node => node.role === 'assistant');
}

describe('hook 擋下的這一輪從存檔拿掉（ADR-0292）', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    h.sessions = [{ id: 's1', title: 't', messages: [], updatedAt: 1 }];
    h.wire.mockResolvedValue(undefined);
    h.stopNotice.mockReturnValue(false);
    h.oldHomeNotice.mockReturnValue(false);
    h.userSave = null;
  });

  it('送出前的保存被舊家擋下（ADR-0307）→ 不送出、放回文字、這一輪不留下來', async () => {
    h.userSave = { status: 'failed', error_code: ERRORS.SESSION_OLD_HOME_READ_ONLY.id };
    const { result } = renderHook(() => useStreamRegistry(), { wrapper });
    let started: boolean | undefined;
    await act(async () => { started = await result.current.startStream(params); });
    expect(started).toBe(false);
    expect(h.wire).not.toHaveBeenCalled();
    expect(h.onHookBlocked.mock.calls).toEqual([[false]]);
    expect(result.current.getStream('s1')).toBeUndefined();
  });

  it('整段對話太大（413，ADR-0264）→ 只退掉這一則：不送出、說是太大、不留等人核對的串流', async () => {
    h.userSave = { status: 'failed', error_code: ERRORS.REQUEST_TOO_LARGE.id, overflow: 10 };
    const { result } = renderHook(() => useStreamRegistry(), { wrapper });
    let started: boolean | undefined;
    await act(async () => { started = await result.current.startStream(params); });
    expect(started).toBe(false);
    expect(h.wire).not.toHaveBeenCalled();
    expect(h.saveOptions).toEqual({ backOut: true });
    expect(h.onHookBlocked.mock.calls).toEqual([[true]]);
    expect(result.current.getStream('s1')).toBeUndefined();
  });

  it('送出前的保存因為別的原因失敗 → 照舊留著等人核對，不放回文字', async () => {
    h.userSave = { status: 'failed', error_code: ERRORS.SESSION_SAVE_FAILED.id };
    const { result } = renderHook(() => useStreamRegistry(), { wrapper });
    await act(async () => { await result.current.startStream(params); });
    expect(h.wire).not.toHaveBeenCalled();
    expect(h.onHookBlocked).not.toHaveBeenCalled();
    expect(result.current.getStream('s1')).toMatchObject({ status: 'error' });
  });

  it('擋下 → 照「後端沒存文字」的完成流程存回沒有這則訊息的樹，並通知放回文字', async () => {
    h.hookNotice.mockReturnValue(true);
    const saved = await savedAfterError(new Error('blocked'));
    expect(saved.tree).toEqual({ messages: {}, currentId: null });
    expect(saved.terminal).toEqual({ status: 'skipped', reason: 'no_text' });
    expect(saved.generation).toBe('completed');
    expect(h.onHookBlocked).toHaveBeenCalledTimes(1);
  });

  it('擋下 → 用被擋文字建的標題換回去，自己取的標題留著', async () => {
    h.hookNotice.mockReturnValue(true);
    h.sessions = [{ id: 's1', title: 'secret', messages: [], updatedAt: 1 }];
    expect((await savedAfterError(new Error('blocked'))).title).toBe('新對話');
    vi.clearAllMocks();
    h.wire.mockResolvedValue(undefined);
    h.stopNotice.mockReturnValue(false);
    h.hookNotice.mockReturnValue(true);
    h.sessions = [{ id: 's1', title: '我的對話', messages: [], updatedAt: 1 }];
    expect((await savedAfterError(new Error('blocked'))).title).toBe('我的對話');
  });

  it('舊家擋下（ADR-0306）→ 和 hook 擋下一樣拿掉這一輪存回、放回文字，不顯示連線錯誤', async () => {
    h.hookNotice.mockReturnValue(false);
    h.oldHomeNotice.mockReturnValue(true);
    const saved = await savedAfterError(new Error('old home'));
    expect(saved.tree).toEqual({ messages: {}, currentId: null });
    expect(saved.terminal).toEqual({ status: 'skipped', reason: 'no_text' });
    expect(saved.generation).toBe('completed');
    expect(h.onHookBlocked).toHaveBeenCalledTimes(1);
    expect(toast.error).not.toHaveBeenCalled(); // 提示由舊家通知自己顯示，不跳連線錯誤
  });

  it('別處停止了這個對話（PROMPT_STOPPED）→ 訊息留著、當成中止，不問 hook 通知', async () => {
    h.stopNotice.mockReturnValue(true);
    const saved = await savedAfterError(new Error('stopped'));
    expect(userNode(saved.tree)?.content).toBe('secret');
    expect(saved.generation).toBe('cancelled');
    expect(assistantNode(saved.tree)?.generationStopped).toBe(true); // 下一輪帶「被停止」記號（ADR-0318）
    expect(h.hookNotice).not.toHaveBeenCalled();
    expect(h.onHookBlocked).not.toHaveBeenCalled();
  });

  it('其他錯誤 → 訊息照舊留著、不當成完成，不通知', async () => {
    h.hookNotice.mockReturnValue(false);
    const saved = await savedAfterError(new Error('network'));
    expect(userNode(saved.tree)?.content).toBe('secret');
    expect(assistantNode(saved.tree)).toBeDefined();
    expect(assistantNode(saved.tree)?.generationStopped).toBeUndefined();
    expect(saved.generation).toBe('error');
    expect(h.onHookBlocked).not.toHaveBeenCalled();
  });
});
