/**
 * 按「繼續」（ADR-0367）：先讀存檔拿版本、再請伺服器接提示、再讀一次，照重新產生沿用提示那則送出
 * （帶 origin，不是你打的字）。哪一步沒成就停下來，不送出。骨架同 editRegenerate。
 */
import React from 'react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { renderHook, act } from '@testing-library/react';

const h = vi.hoisted(() => ({
  sendStream: vi.fn(), prepareResume: vi.fn(), requestContinue: vi.fn(), steps: [] as string[],
}));
vi.mock('@/hooks/useArtifacts', () => ({
  useArtifacts: Object.assign(() => ({}), { getState: () => ({ setManuallyClosed: vi.fn() }) }),
}));
vi.mock('@/hooks/useArtifactExtractor', () => ({ useArtifactExtractor: () => ({ processStreamChunk: vi.fn(), finalizeStream: vi.fn() }) }));
vi.mock('@/hooks/useAvatarSync', () => ({ useAvatarSync: () => {} }));
vi.mock('@/hooks/useChatStream', () => ({ useChatStream: () => ({ handleSendStream: h.sendStream, handleStopGeneration: vi.fn() }) }));
vi.mock('@/hooks/useContinueTurn', () => ({ useContinueTurn: () => h.requestContinue }));
vi.mock('../ModelProvider', () => ({ useModels: () => ({ availableModels: [], selectedModel: 'Soul', setSelectedModel: vi.fn() }) }));
const node = (id: string, parentId: string | null, role: 'user' | 'assistant', childrenIds: string[], extra = {}) =>
  ({ id, parentId, childrenIds, role, content: id, ...extra });
const cut = {
  messages: { u: node('u', null, 'user', ['a']), a: node('a', 'u', 'assistant', [], { interrupted: true, generationFailed: true }) },
  currentId: 'a',
};
const prompt = node('p', 'a', 'user', [], { name: 'System', origin: 'continue', content: '【系統】繼續' });
const continued = { messages: { ...cut.messages, a: { ...cut.messages.a, childrenIds: ['p'] }, p: prompt }, currentId: 'p' };
const session = (messages: unknown, revision = 'rev') => ({ id: 's1', title: 's1', messages, updatedAt: 1, agent_id: 'Soul', revision });
const sessions = [session(cut)];
vi.mock('../SessionListProvider', () => ({ useSessionList: () => ({
  sessions, setSessions: vi.fn(), syncSession: vi.fn(), updateSession: vi.fn(), refreshSessions: vi.fn(), prepareResume: h.prepareResume,
}) }));
vi.mock('../StreamRegistryProvider', () => ({ useStreamRegistry: () => ({
  getStream: () => undefined, streamingSessionIds: [], checkSessionStream: vi.fn(),
}) }));
vi.mock('react-i18next', () => ({ useTranslation: () => ({ t: (k: string) => k }) }));
vi.mock('../../connections', () => ({ getActiveProxyUrl: () => 'http://x', fetchTouka: vi.fn() }));
vi.mock('sonner', () => ({ toast: { info: vi.fn(), error: vi.fn(), success: vi.fn() } }));

import { toast } from 'sonner';
import { ChatProvider, useChat } from '../ChatProvider';

const wrapper = ({ children }: { children: React.ReactNode }) => <ChatProvider>{children}</ChatProvider>;

function openChat() {
  const { result } = renderHook(() => useChat(), { wrapper });
  act(() => { result.current.setActiveSessionId('s1'); });
  return result;
}

beforeEach(() => {
  vi.clearAllMocks();
  h.steps = [];
  h.prepareResume.mockImplementation(async () => {
    h.steps.push('read');
    return session(h.steps.includes('continue') ? continued : cut);
  });
  h.requestContinue.mockImplementation(async () => {
    h.steps.push('continue');
    return { ok: true, userParentId: 'p' };
  });
  h.sendStream.mockImplementation(async () => { h.steps.push('send'); });
});

describe('按「繼續」', () => {
  it('reads the stored copy, asks the server, reads again, then sends the prompt as a reused turn', async () => {
    const chat = openChat();
    await act(async () => { await chat.current.handleContinue('a'); });
    expect(h.steps).toEqual(['read', 'continue', 'read', 'send']);
    expect(h.requestContinue).toHaveBeenCalledWith('s1', 'rev', 'a');
    const [text, attachment, parent, , onHookBlocked, source] = h.sendStream.mock.calls[0];
    expect([text, attachment, parent, onHookBlocked]).toEqual(['【系統】繼續', null, 'a', undefined]);
    expect(source).toEqual({ reuseUserId: 'p', origin: 'continue' });
  });

  it('does not send when the server refuses', async () => {
    h.requestContinue.mockResolvedValueOnce({ ok: false, code: 'SESSION_OLD_HOME_READ_ONLY' });
    const chat = openChat();
    await act(async () => { await chat.current.handleContinue('a'); });
    expect(h.sendStream).not.toHaveBeenCalled();
    expect(toast.error).toHaveBeenCalledTimes(1);
  });

  it('does not ask the server when the stored copy cannot be read', async () => {
    h.prepareResume.mockResolvedValueOnce(undefined);
    const chat = openChat();
    await act(async () => { await chat.current.handleContinue('a'); });
    expect(h.requestContinue).not.toHaveBeenCalled();
    expect(h.sendStream).not.toHaveBeenCalled();
    expect(toast.error).toHaveBeenCalledTimes(1);
  });

  it('does not ask the server when the stored copy can no longer continue', async () => {
    h.prepareResume.mockResolvedValueOnce(session({ ...cut, currentId: 'u' }));
    const chat = openChat();
    await act(async () => { await chat.current.handleContinue('a'); });
    expect(h.requestContinue).not.toHaveBeenCalled();
    expect(h.sendStream).not.toHaveBeenCalled();
  });

  it('a dangling prompt only does the last step', async () => {
    h.prepareResume.mockImplementation(async () => { h.steps.push('read'); return session(continued); });
    const chat = openChat();
    await act(async () => { await chat.current.handleContinue('p'); });
    expect(h.steps).toEqual(['read', 'send']);
    expect(h.sendStream.mock.calls[0][5]).toEqual({ reuseUserId: 'p', origin: 'continue' });
  });

  it('a second press while the first is still going does nothing', async () => {
    let release = () => {};
    h.requestContinue.mockImplementationOnce(() => new Promise(resolve => {
      release = () => resolve({ ok: true, userParentId: 'p' });
      h.steps.push('continue');
    }));
    const chat = openChat();
    let first: Promise<void> = Promise.resolve();
    await act(async () => { first = chat.current.handleContinue('a'); await Promise.resolve(); });
    await act(async () => { await chat.current.handleContinue('a'); });
    await act(async () => { release(); await first; });
    expect(h.requestContinue).toHaveBeenCalledTimes(1);
    expect(h.sendStream).toHaveBeenCalledTimes(1);
  });
});
