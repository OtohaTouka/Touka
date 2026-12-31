/**
 * ADR-0357：這一輪那則怎麼來的由 ChatProvider 標——輸入框送出標 typed；改自己那則重送標改了哪一則；
 * 重新產生沿用原本那則、兩個都不標；改 AI 的回覆就地存檔、不送出。骨架同 touchPort。
 * 整段對話太大沒送出時，打的、改的、排隊的字都要留得住（ADR-0264）。
 */
import React from 'react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { renderHook, act } from '@testing-library/react';
import { ERRORS } from '@/lib/error_codes';
import type { TreeHistory } from '@/lib/tree_history';

const h = vi.hoisted(() => ({
  sendStream: vi.fn(), update: vi.fn(), selectModel: vi.fn(), model: 'Soul', status: undefined as string | undefined,
}));
vi.mock('@/hooks/useArtifacts', () => ({
  useArtifacts: Object.assign(() => ({}), { getState: () => ({ setManuallyClosed: vi.fn() }) }),
}));
vi.mock('@/hooks/useArtifactExtractor', () => ({ useArtifactExtractor: () => ({ processStreamChunk: vi.fn(), finalizeStream: vi.fn() }) }));
vi.mock('@/hooks/useAvatarSync', () => ({ useAvatarSync: () => {} }));
vi.mock('@/hooks/useChatStream', () => ({ useChatStream: () => ({ handleSendStream: h.sendStream, handleStopGeneration: vi.fn() }) }));
vi.mock('../ModelProvider', () => ({ useModels: () => ({ availableModels: [], selectedModel: h.model, setSelectedModel: h.selectModel }) }));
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
vi.mock('../SessionListProvider', () => ({ useSessionList: () => ({ sessions, setSessions: vi.fn(), syncSession: vi.fn(), updateSession: h.update, refreshSessions: async () => sessions, getSession: (id: string) => sessions.find(one => one.id === id) }) }));
vi.mock('../StreamRegistryProvider', () => ({ useStreamRegistry: () => ({
  getStream: () => h.status && { status: h.status, tree }, streamingSessionIds: [], checkSessionStream: vi.fn(),
}) }));
vi.mock('react-i18next', () => ({ useTranslation: () => ({ t: (k: string) => k }) }));
vi.mock('../../connections', () => ({ getActiveProxyUrl: () => 'http://x', fetchTouka: vi.fn(),
  captureRequestScope: () => 'me', isRequestScopeCurrent: () => true }));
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
  Object.assign(h, { status: undefined, model: 'Soul' });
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

  it('改 AI 的回覆：就地改存檔裡那一則、原本寫的一起存，不送出', async () => {
    const chat = openChat();
    await act(async () => { chat.current.handleEditMessage('a1', '改過的回覆', 'a1'); });
    expect(h.sendStream).not.toHaveBeenCalled();
    expect(h.update).toHaveBeenCalledTimes(1);
    const [id, change] = h.update.mock.calls[0] as [string, (current: unknown) => { messages: TreeHistory }];
    expect(id).toBe('s1');
    const saved = change(sessions[0]).messages;
    expect(saved.messages.a1).toMatchObject({ content: '改過的回覆', replacedContent: 'a1' });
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

describe('整段對話太大沒送出（413，ADR-0264）：字不能不見', () => {
  /** 送出後說太大；`answer()` 之前可以先在畫面上做別的事。 */
  const tooLarge = () => {
    let answer!: () => void;
    const answered = new Promise<void>(done => { answer = done; });
    h.sendStream.mockImplementationOnce(async (...turn: unknown[]) => {
      await answered;
      (turn[4] as undefined | ((id: string, tooLarge?: boolean) => void))?.('s1', true);
    });
    return answer;
  };

  it('打的字：留在輸入框，不重複；附件也還在', async () => {
    const chat = openChat();
    act(() => { chat.current.setInputValue('打的字'); chat.current.setAttachment(picture as never); });
    tooLarge()();
    await act(async () => { await chat.current.handleSend(); });
    expect(chat.current.inputValue).toBe('打的字');
    expect(chat.current.attachment).toEqual(picture);
  });

  it.each([
    ['輸入框空的：放回', '', '改過的字'],
    ['有別的字：兩段都在', '草稿', '草稿\n\n改過的字'],
    ['已經放回過（又按了一次）：不重複', '草稿\n\n改過的字', '草稿\n\n改過的字'],
    ['別的字剛好包含它：照樣放回', '還沒改過的字呢', '還沒改過的字呢\n\n改過的字'],
  ])('編輯重送，%s', async (_case, before, after) => {
    const chat = openChat();
    act(() => { chat.current.setInputValue(before); });
    tooLarge()();
    await act(async () => { chat.current.handleEditMessage('u2', '改過的字', 'u2'); });
    expect(chat.current.inputValue).toBe(after);
  });

  it('排隊自動送出的插話：放回輸入框', async () => {
    const chat = openChat();
    tooLarge()();
    await act(async () => { await chat.current.handleSend('排隊的話', 'a2'); });
    expect(chat.current.inputValue).toBe('排隊的話');
  });

  it('打的字送出後又接著打：不重複放一次', async () => {
    const chat = openChat();
    act(() => { chat.current.setInputValue('打的字'); });
    const answer = tooLarge();
    await act(async () => { void chat.current.handleSend(); });
    act(() => { chat.current.setInputValue('打的字，還有'); });
    await act(async () => { answer(); });
    expect(chat.current.inputValue).toBe('打的字，還有');
  });

  it('打的字送出後改打別的：接在後面，兩句都在', async () => {
    const chat = openChat();
    act(() => { chat.current.setInputValue('打的字'); });
    const answer = tooLarge();
    await act(async () => { void chat.current.handleSend(); });
    act(() => { chat.current.setInputValue('別的'); });
    await act(async () => { answer(); });
    expect(chat.current.inputValue).toBe('別的\n\n打的字');
  });

  it.each([
    ['有草稿：接在後面', (chat: ReturnType<typeof openChat>) => {
      chat.current.setInputValue('原本的草稿');
    }, '原本的草稿\n\n改過的字'],
    ['沒有草稿：建一份', () => {}, '改過的字'],
  ])('已經切到別段對話，那段%s；不動現在的輸入框，切回來就看得到', async (_case, before, after) => {
    const chat = openChat();
    act(() => { before(chat); });
    const answer = tooLarge();
    await act(async () => { chat.current.handleEditMessage('u2', '改過的字', 'u2'); });
    if (chat.current.inputValue) await act(async () => { chat.current.handleSwitchSession('s2'); });
    else act(() => { chat.current.setActiveSessionId('s2'); }); // 開新對話：離開的那段不留草稿
    act(() => { chat.current.setInputValue('別段的草稿'); });
    await act(async () => { answer(); });
    expect(chat.current.inputValue).toBe('別段的草稿');
    await act(async () => { chat.current.handleSwitchSession('s1'); });
    expect(chat.current.inputValue).toBe(after);
    expect(h.selectModel).toHaveBeenLastCalledWith('Soul');
  });

  it('沒綁對象的對話：放回草稿時不換掉那段選好的模型', async () => {
    (sessions[0] as { agent_id?: string }).agent_id = undefined;
    try {
      const chat = openChat();
      act(() => { chat.current.setInputValue('原本的草稿'); });
      const answer = tooLarge();
      await act(async () => { chat.current.handleEditMessage('u2', '改過的字', 'u2'); });
      await act(async () => { chat.current.handleSwitchSession('s2'); });
      h.model = 'Other';
      act(() => { chat.current.setInputValue('別段的草稿'); });
      await act(async () => { answer(); });
      await act(async () => { chat.current.handleSwitchSession('s1'); });
      expect(chat.current.inputValue).toBe('原本的草稿\n\n改過的字');
      expect(h.selectModel).toHaveBeenLastCalledWith('Soul');
    } finally { sessions[0].agent_id = 'Soul'; }
  });

  it('沒綁對象的對話：送出後改選別的模型才切走，留著後來選的那個', async () => {
    (sessions[0] as { agent_id?: string }).agent_id = undefined;
    try {
      const chat = openChat();
      const answer = tooLarge();
      await act(async () => { chat.current.handleEditMessage('u2', '改過的字', 'u2'); });
      h.model = 'Other';
      act(() => { chat.current.setInputValue('原本的草稿'); });
      await act(async () => { chat.current.handleSwitchSession('s2'); });
      await act(async () => { answer(); });
      await act(async () => { chat.current.handleSwitchSession('s1'); });
      expect(chat.current.inputValue).toBe('原本的草稿\n\n改過的字');
      expect(h.selectModel).toHaveBeenLastCalledWith('Other');
    } finally { sessions[0].agent_id = 'Soul'; }
  });

  it('重新產生：那則本來就在對話裡，不倒進輸入框', async () => {
    const chat = openChat();
    tooLarge()();
    await act(async () => { chat.current.handleRegenerate('a2'); });
    tooLarge()();
    await act(async () => { chat.current.handleRegenerate('b1'); });
    expect(chat.current.inputValue).toBe('');
  });

  it('先換綁靈魂時就太大：字一樣放回', async () => {
    sessions[0].agent_id = 'Other';
    try {
      const chat = openChat();
      h.update.mockResolvedValueOnce({ status: 'failed', error_code: ERRORS.REQUEST_TOO_LARGE.id, overflow: 1 });
      await act(async () => { await chat.current.handleSend('排隊的話', 'a2'); });
      expect(h.sendStream).not.toHaveBeenCalled();
      expect(chat.current.inputValue).toBe('排隊的話');
      expect(h.update.mock.calls[0][3]).toEqual({ backOut: true }); // 換綁也退掉就好，不停住整段對話
    } finally { sessions[0].agent_id = 'Soul'; }
  });

  it('hook 擋下照舊：只有打的字、輸入框空著才放回', async () => {
    const chat = openChat();
    h.sendStream.mockImplementationOnce(async (...turn: unknown[]) => { (turn[4] as (id: string) => void)('s1'); });
    await act(async () => { chat.current.handleEditMessage('u2', '改過的字', 'u2'); });
    expect(chat.current.inputValue).toBe('');
  });
});
