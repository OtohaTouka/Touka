/**
 * ADR-0357：這一輪那則怎麼來的由 ChatProvider 標——輸入框送出標 typed；改自己那則重送標改了哪一則；
 * 重新產生沿用原本那則、兩個都不標；改 AI 的回覆就地存檔、不送出。骨架同 touchPort。
 */
import React from 'react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { renderHook, act } from '@testing-library/react';
import type { TreeHistory } from '@/lib/tree_history';

const h = vi.hoisted(() => ({
  sendStream: vi.fn(), update: vi.fn(), status: undefined as string | undefined,
}));
vi.mock('@/hooks/useArtifacts', () => ({
  useArtifacts: Object.assign(() => ({}), { getState: () => ({ setManuallyClosed: vi.fn() }) }),
}));
vi.mock('@/hooks/useArtifactExtractor', () => ({ useArtifactExtractor: () => ({ processStreamChunk: vi.fn(), finalizeStream: vi.fn() }) }));
vi.mock('@/hooks/useAvatarSync', () => ({ useAvatarSync: () => {} }));
vi.mock('@/hooks/useChatStream', () => ({ useChatStream: () => ({ handleSendStream: h.sendStream, handleStopGeneration: vi.fn() }) }));
vi.mock('../ModelProvider', () => ({ useModels: () => ({ availableModels: [], selectedModel: 'Soul', setSelectedModel: vi.fn() }) }));
const node = (id: string, parentId: string | null, role: 'user' | 'assistant' | 'system', childrenIds: string[], extra = {}) =>
  ({ id, parentId, childrenIds, role, content: id, ...extra });
const picture = { type: 'image', url: 'data:image/png;base64,AA==', name: 'a.png' };
const tree = {
  messages: {
    u1: node('u1', null, 'user', ['a1'], { attachment: picture }), a1: node('a1', 'u1', 'assistant', ['b1']),
    b1: node('b1', 'a1', 'assistant', ['u2']), u2: node('u2', 'b1', 'user', ['a2']), a2: node('a2', 'u2', 'assistant', []),
  },
  currentId: 'a2',
};
const sessions = [{ id: 's1', title: 's1', messages: tree, updatedAt: 1, agent_id: 'Soul', auth_level: 'Manual' }];
vi.mock('../SessionListProvider', () => ({ useSessionList: () => ({ sessions, setSessions: vi.fn(), syncSession: vi.fn(), updateSession: h.update, refreshSessions: vi.fn() }) }));
vi.mock('../StreamRegistryProvider', () => ({ useStreamRegistry: () => ({
  getStream: () => h.status && { status: h.status, tree }, streamingSessionIds: [], checkSessionStream: vi.fn(),
}) }));
vi.mock('react-i18next', () => ({ useTranslation: () => ({ t: (k: string) => k }) }));
vi.mock('../../connections', () => ({ getActiveProxyUrl: () => 'http://x', fetchTouka: vi.fn() }));
vi.mock('sonner', () => ({ toast: { info: vi.fn(), error: vi.fn(), success: vi.fn() } }));

import { ChatProvider, useChat } from '../ChatProvider';

const wrapper = ({ children }: { children: React.ReactNode }) => <ChatProvider>{children}</ChatProvider>;

function openChat() {
  const { result } = renderHook(() => useChat(), { wrapper });
  act(() => { result.current.setActiveSessionId('s1'); });
  return result;
}

/** 送出的 [文字, 附件, 接在哪, 怎麼來的]。 */
const sent = () => h.sendStream.mock.calls.map(call => [call[0], call[1], call[2], call[5]]);

beforeEach(() => {
  vi.clearAllMocks();
  h.status = undefined;
  h.update.mockResolvedValue({ status: 'saved', representation: 'full', revision: 'r' });
});

describe('這一輪那則怎麼來的（ADR-0357）', () => {
  it('輸入框與沒送達的插話自動送出：標 typed', async () => {
    const chat = openChat();
    act(() => { chat.current.setInputValue('打的字'); });
    await act(async () => { await chat.current.handleSend(); });
    await act(async () => { await chat.current.handleSend('沒送達的插話', 'a2'); });
    expect(sent()).toEqual([['打的字', null, undefined, { typed: true }], ['沒送達的插話', null, 'a2', { typed: true }]]);
  });

  it('重新產生：沿用原本那則與它的附件，不標 typed，不動輸入框', async () => {
    const chat = openChat();
    act(() => { chat.current.setInputValue('草稿'); });
    await act(async () => { chat.current.handleRegenerate('a1'); });
    await act(async () => { chat.current.handleRegenerate('a2'); });
    expect(sent()).toEqual([
      ['u1', picture, null, { reuseUserId: 'u1' }], ['u2', null, 'b1', { reuseUserId: 'u2' }],
    ]);
    await act(async () => { h.sendStream.mock.calls[0][3]?.(); }); // 開始了：不清輸入框
    expect(chat.current.inputValue).toBe('草稿');
  });

  it('上一則不是你的訊息：照舊複製成新的一則，仍不標 typed', async () => {
    const chat = openChat();
    await act(async () => { chat.current.handleRegenerate('b1'); });
    expect(sent()).toEqual([['a1', null, 'a1', { origin: undefined }]]);
  });

  it('改自己那則重送：標改了哪一則，不標 typed', async () => {
    const chat = openChat();
    await act(async () => { chat.current.handleEditMessage('u2', '改過的字', '打開時的字'); });
    expect(sent()).toEqual([['改過的字', null, 'b1', { origin: undefined, editedFrom: { id: 'u2', text: '打開時的字' } }]]);
    expect(h.update).not.toHaveBeenCalled();
  });

  it('改 AI 的回覆：就地改存檔裡那一則，不送出', async () => {
    const chat = openChat();
    await act(async () => { chat.current.handleEditMessage('a1', '改過的回覆', 'a1'); });
    expect(h.sendStream).not.toHaveBeenCalled();
    expect(h.update).toHaveBeenCalledTimes(1);
    const [id, change] = h.update.mock.calls[0] as [string, (current: unknown) => { messages: TreeHistory }];
    expect(id).toBe('s1');
    const saved = change(sessions[0]).messages;
    expect(saved.messages.a1.content).toBe('改過的回覆');
    expect(saved.currentId).toBe('a2');
    expect(Object.keys(saved.messages)).toEqual(Object.keys(tree.messages));
  });

  it('刪掉重新產生的回覆：停在畫面上的舊回覆，下一則接得到它', async () => {
    const both = { messages: { ...tree.messages, u2: node('u2', 'b1', 'user', ['a2', 'a3']), a3: node('a3', 'u2', 'assistant', []) }, currentId: 'a3' };
    sessions[0].messages = both;
    try {
      const chat = openChat();
      await act(async () => { chat.current.handleDeleteMessage('a3'); });
      const [, change] = h.update.mock.calls[0] as [string, (current: unknown) => { messages: TreeHistory }];
      const saved = change(sessions[0]).messages;
      expect(saved.currentId).toBe('a2');
      expect(saved.messages.u2.childrenIds).toEqual(['a2']);
    } finally { sessions[0].messages = tree; }
  });

  it('切到後面還有訊息的分支：停在畫面上的最後一則', async () => {
    const chat = openChat();
    await act(async () => { chat.current.handleSwitchMessage('a1'); });
    const [, change] = h.update.mock.calls[0] as [string, (current: unknown) => { messages: TreeHistory }];
    expect(change(sessions[0]).messages.currentId).toBe('a2');
  });

  it('別人放的那則寫上你那則的 id：重新產生與編輯都指到它自己，不指到你那則', async () => {
    const borrowed = { messages: { ...tree.messages, k: node('u2', 'b1', 'user', ['x'], { content: '別人的字' }), x: node('x', 'k', 'assistant', []) }, currentId: 'x' };
    sessions[0].messages = borrowed;
    try {
      const chat = openChat();
      await act(async () => { chat.current.handleRegenerate('x'); });
      const shown = chat.current.history.messages.k;
      await act(async () => { chat.current.handleEditMessage(shown.id, '改過的字', shown.content); });
      expect(sent().map(call => call[3])).toEqual([{ reuseUserId: 'k' }, { origin: undefined, editedFrom: { id: 'k', text: '別人的字' } }]);
    } finally { sessions[0].messages = tree; }
  });

  it('沒改、改成空白：不存也不送', async () => {
    const chat = openChat();
    await act(async () => { chat.current.handleEditMessage('a1', 'a1', 'a1'); chat.current.handleEditMessage('a1', '  ', 'a1'); });
    expect(h.update).not.toHaveBeenCalled();
    expect(h.sendStream).not.toHaveBeenCalled();
  });

  it('正在回覆時不重新產生、不改 AI 的回覆（串流完成時會整份蓋回）', async () => {
    h.status = 'streaming';
    const chat = openChat();
    await act(async () => { chat.current.handleRegenerate('a1'); chat.current.handleEditMessage('a1', '改過的回覆', 'a1'); });
    expect(h.sendStream).not.toHaveBeenCalled();
    expect(h.update).not.toHaveBeenCalled();
  });
});
