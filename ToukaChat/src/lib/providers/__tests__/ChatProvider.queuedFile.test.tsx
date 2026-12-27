/**
 * 送出時要存的檔沒存成（或無痕不收），這一輪就不送：字要還在。打的字本來就在輸入框裡；生成中排隊、回合結束自動
 * 送出的那句（ADR-0249）已經從佇列拿掉，要接回輸入框；送出後才被 hook 擋下的也一樣。另外：一個檔正在存的時候，
 * 別段對話的送出不帶它。
 *
 * ChatProvider、useChatStream、useInterjectionComposer 與 storeAttachment 都是真的；只換掉連線、清單與串流登錄表。
 */
import React from 'react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { renderHook, act } from '@testing-library/react';
import { toast } from 'sonner';
import type { Session } from '@/lib/types';

const h = vi.hoisted(() => ({
  sessions: [] as Session[], streams: {} as Record<string, unknown>, startStream: vi.fn(), upload: vi.fn(), pick: vi.fn(), model: 'Fay', sameUser: true,
}));
vi.mock('@/hooks/useArtifacts', () => ({
  useArtifacts: Object.assign(() => ({}), { getState: () => ({ setManuallyClosed: vi.fn() }) }),
}));
vi.mock('@/hooks/useArtifactExtractor', () => ({ useArtifactExtractor: () => ({ processStreamChunk: vi.fn(), finalizeStream: vi.fn() }) }));
vi.mock('@/hooks/useAvatarSync', () => ({ useAvatarSync: () => {} }));
vi.mock('../ModelProvider', () => ({ useModels: () => ({ availableModels: [], selectedModel: h.model, setSelectedModel: h.pick }) }));
vi.mock('../DebugProvider', () => ({ useDebug: () => ({ setLastRequestPayload: vi.fn(), setIsSimulationMode: vi.fn() }) }));
vi.mock('../SessionListProvider', () => ({ useSessionList: () => ({
  sessions: h.sessions, getSession: (id: string) => h.sessions.find(one => one.id === id), setSessions: vi.fn(),
  syncSession: vi.fn(async () => ({ status: 'saved' })), updateSession: vi.fn(async () => ({ status: 'saved' })),
  refreshSessions: async () => h.sessions,
}) }));
vi.mock('../StreamRegistryProvider', () => ({ useStreamRegistry: () => ({
  getStream: (id: string) => h.streams[id], streamingSessionIds: [], checkSessionStream: vi.fn(), startStream: h.startStream, stopStream: vi.fn(),
}) }));
vi.mock('../../connections', async (original) => ({
  ...(await original<typeof import('../../connections')>()), fetchTouka: h.upload, getActiveProxyUrl: () => 'http://x',
  captureRequestScope: () => ({}), isRequestScopeCurrent: () => h.sameUser,
}));

import { ChatProvider, useChat } from '../ChatProvider';
import { useInterjectionComposer } from '@/hooks/useInterjectionComposer';
import { useInterjectionStore } from '@/lib/chat/interjectionStore';
import { getLinearMessages } from '@/lib/tree_history';

const node = (id: string, parentId: string | null, role: 'user' | 'assistant', childrenIds: string[]) =>
  ({ id, parentId, childrenIds, role, content: id });
const tree = { messages: { u1: node('u1', null, 'user', ['a1']), a1: node('a1', 'u1', 'assistant', []) }, currentId: 'a1' };
const session = (id: string, extra = {}): Session =>
  ({ id, title: id, messages: tree, updatedAt: 1, agent_id: 'Fay', auth_level: 'Manual', ...extra }) as unknown as Session;
const file = { type: 'file_ref', url: '', name: 'a.pdf', file: new File(['x'], 'a.pdf') };
const refused = () => new Response('{"detail":{"code":"UPLOAD_TOO_LARGE"}}', { status: 413 });
const stored = () => new Response('{"filename":"a.pdf","relpath":"outputs/uploads/A/a.pdf","mime":"application/pdf","size":1}');

/** 和 ChatArea 一樣把輸入框接上 ChatProvider；`replying` 是正在回覆的對話。 */
function openChat(replying: string[] = ['A']) {
  h.streams = Object.fromEntries(replying.map(id => [id, { status: 'streaming', tree, assistantMsgId: 'a1' }]));
  const { result, rerender } = renderHook(() => {
    const chat = useChat();
    const composer = useInterjectionComposer({
      sessionId: chat.activeSessionId, isSending: chat.isSending, disabled: chat.isUploading, inputValue: chat.inputValue,
      setInputValue: chat.setInputValue, send: chat.handleSend, stop: chat.handleStopGeneration,
      lastMessage: getLinearMessages(chat.history).at(-1),
    });
    return { chat, composer };
  }, { wrapper: ({ children }: { children: React.ReactNode }) => <ChatProvider>{children}</ChatProvider> });
  act(() => { result.current.chat.setActiveSessionId('A'); });
  return {
    chat: () => result.current.chat,
    attach: () => act(() => { result.current.chat.setAttachment(file); }),
    type: (text: string) => act(() => { result.current.chat.setInputValue(text); }),
    /** 打一句、按下 Enter 那條路排進佇列（還沒拿到 stream_id：留在前端）。 */
    queue: async (text: string) => {
      act(() => { result.current.chat.setInputValue(text); });
      await act(async () => { result.current.composer.queueInput(); });
    },
    go: (id: string) => act(async () => { result.current.chat.handleSwitchSession(id); }),
    /** 這段對話的回合正常結束。 */
    finish: async (id: string) => {
      delete h.streams[id];
      await act(async () => { rerender(); });
    },
  };
}

/** 上傳先停著，叫了才回。 */
function heldUpload() {
  let answer!: (response: Response) => void;
  h.upload.mockImplementationOnce(() => new Promise<Response>(resolve => { answer = resolve; }));
  return (response: Response) => act(async () => { answer(response); });
}

const sentTexts = () => h.startStream.mock.calls.map(([turn]) => [turn.sessionId, turn.userText, turn.attachment?.relpath]);

beforeEach(() => {
  vi.clearAllMocks();
  vi.spyOn(toast, 'error').mockReturnValue('');
  vi.spyOn(toast, 'warning').mockReturnValue('');
  useInterjectionStore.setState({ bySession: {} });
  h.model = 'Fay';
  h.sameUser = true;
  h.sessions = [session('A'), session('B')];
  h.startStream.mockResolvedValue(true);
  h.upload.mockImplementation(async () => refused());
});

describe('排隊的那句帶著存不成的檔', () => {
  it('沒送出：字回到輸入框，檔留著；拿掉檔再送一次就送得出去', async () => {
    const one = openChat();
    one.attach();
    await one.queue('看這份');
    expect(one.chat().inputValue).toBe('');
    await one.finish('A');
    expect(toast.error).toHaveBeenCalledTimes(1);
    expect(h.startStream).not.toHaveBeenCalled();
    expect(one.chat().inputValue).toBe('看這份');
    expect(one.chat().attachment).toBe(file);
    expect(useInterjectionStore.getState().bySession.A).toEqual([]);

    act(() => { one.chat().setAttachment(null); });
    await act(async () => { await one.chat().handleSend(); });
    expect(sentTexts()).toEqual([['A', '看這份', undefined]]);
    expect(one.chat().inputValue).toBe('');
  });

  it('排了好幾句：整段放回，一句都不少、不重複', async () => {
    const one = openChat();
    one.attach();
    for (const text of ['第一句', '第二句', '第三句']) await one.queue(text);
    await one.finish('A');
    expect(one.chat().inputValue).toBe('第一句\n\n第二句\n\n第三句');
  });

  it('輸入框已經有字、存檔時又打了字：接在後面，不蓋掉', async () => {
    const answer = heldUpload();
    const one = openChat();
    one.attach();
    await one.queue('看這份');
    one.type('草稿');
    await one.finish('A');
    one.type('草稿又打了');
    await answer(refused());
    expect(one.chat().inputValue).toBe('草稿又打了\n\n看這份');
  });

  it.each(['切到別段對話', '開了新對話'])('存檔時%s：放進原本那段的草稿，不進現在這段', async (how) => {
    const answer = heldUpload();
    const one = openChat();
    one.attach();
    await one.queue('看這份');
    await one.finish('A');
    if (how === '開了新對話') await act(async () => { one.chat().handleNewSession(); });
    else await one.go('B');
    one.type('現在這段的字');
    await answer(refused());
    expect(one.chat().inputValue).toBe('現在這段的字');
    await one.go('A');
    expect(one.chat().inputValue).toBe('看這份');
  });

  it('無痕對話不收：一樣放回輸入框', async () => {
    h.sessions = [session('A', { incognito: true })];
    const one = openChat();
    one.attach();
    await one.queue('看這份');
    await one.finish('A');
    expect(toast.warning).toHaveBeenCalledTimes(1);
    expect(h.upload).not.toHaveBeenCalled();
    expect(one.chat().inputValue).toBe('看這份');
    expect(one.chat().attachment).toBe(file);
  });

  it('存成了：照舊自動送出，輸入框裡的草稿不動', async () => {
    h.upload.mockImplementation(async () => stored());
    const one = openChat();
    one.attach();
    await one.queue('看這份');
    one.type('草稿');
    await one.finish('A');
    expect(sentTexts()).toEqual([['A', '看這份', 'outputs/uploads/A/a.pdf']]);
    expect(one.chat().inputValue).toBe('草稿');
    expect(one.chat().attachment).toBeNull();
  });
});

describe('送出後才被擋下的也走這條路（hook，ADR-0292；剛變成舊家，ADR-0306）', () => {
  const block = () => act(async () => { h.startStream.mock.calls[0][0].onHookBlocked(); });

  it('排隊的那句：接在現有的字後面', async () => {
    const one = openChat();
    await one.queue('看這份');
    one.type('草稿');
    await one.finish('A');
    await block();
    expect(one.chat().inputValue).toBe('草稿\n\n看這份');
  });

  it.each([['還空著：放回', '', '看這份'], ['只剩空白：放回', '  ', '看這份'], ['又打了字：不動', '別的', '別的']])('打的那句，輸入框%s', async (_name, now, shown) => {
    const one = openChat([]);
    one.type('看這份');
    await act(async () => { await one.chat().handleSend(); });
    one.type(now);
    await block();
    expect(one.chat().inputValue).toBe(shown);
  });

  it('打的那句，已經切走：放進原本那段的草稿', async () => {
    const one = openChat([]);
    one.type('看這份');
    await act(async () => { await one.chat().handleSend(); });
    await one.go('B');
    await block();
    expect(one.chat().inputValue).toBe('');
    await one.go('A');
    expect(one.chat().inputValue).toBe('看這份');
  });
});

describe('不是排隊的：照舊', () => {
  it.each([['沒動', '看這份'], ['又改過', '看這份報告']])('打字送出沒存成（存檔時%s）：字還在，不變兩份', async (_name, now) => {
    const answer = heldUpload();
    const one = openChat([]);
    one.attach();
    one.type('看這份');
    await act(async () => { void one.chat().handleSend(); });
    one.type(now);
    await answer(refused());
    expect(one.chat().inputValue).toBe(now);
    expect(one.chat().attachment).toBe(file);
  });

  it('第一則就帶檔、存檔時開了新對話：字放進原本那段的草稿，回去時還是那時選的靈魂', async () => {
    h.sessions = [session('A', { messages: [] })];
    const answer = heldUpload();
    const one = openChat([]);
    one.attach();
    one.type('看這份');
    await act(async () => { void one.chat().handleSend(); });
    h.model = 'plain-model';
    await act(async () => { one.chat().handleNewSession(); });
    await answer(refused());
    expect(one.chat().inputValue).toBe('');
    h.pick.mockClear();
    await one.go('A');
    expect(one.chat().inputValue).toBe('看這份');
    expect(h.pick.mock.calls).toEqual([['Fay']]);
  });

  it.each([['沒存成', false], ['無痕不收', true]])('改過的那則重送%s：不動輸入框', async (_name, incognito) => {
    h.sessions = [session('A', { incognito })];
    const one = openChat([]);
    one.attach();
    one.type('草稿');
    await act(async () => { one.chat().handleEditMessage('u1', '改過的字', 'u1'); });
    expect(h.upload).toHaveBeenCalledTimes(incognito ? 0 : 1);
    expect(h.startStream).not.toHaveBeenCalled();
    expect(one.chat().inputValue).toBe('草稿');
  });
});

describe('一個檔正在存的時候', () => {
  it('切到別段對話，那段排隊的自動送出：不帶這個檔、不再存一次；檔案沒存成時還在', async () => {
    const answer = heldUpload();
    const one = openChat(['B']);
    one.attach();
    one.type('給 A 看');
    await act(async () => { void one.chat().handleSend(); });
    await one.go('B');
    useInterjectionStore.getState().add('B', { id: 'i', text: '給 B 的話', urgent: false, status: 'undelivered', step: null, created_at: 1 });
    await one.finish('B');
    expect(sentTexts()).toEqual([['B', '給 B 的話', undefined]]);
    expect(h.upload).toHaveBeenCalledTimes(1);
    expect(one.chat().isUploading).toBe(true); // 別段送出不算這個檔存完了
    await answer(refused());
    expect(one.chat().isUploading).toBe(false);
    expect(one.chat().attachment).toBe(file);
  });

  it.each([['存成了', stored], ['沒存成', refused]])('登出或換了帳號之後才%s：不送、不說原因、不放回', async (_name, response) => {
    const answer = heldUpload();
    const one = openChat();
    one.attach();
    await one.queue('看這份');
    await one.finish('A');
    h.sameUser = false;
    await answer(response());
    expect(h.startStream).not.toHaveBeenCalled();
    expect(toast.error).not.toHaveBeenCalled();
    expect(one.chat().inputValue).toBe('');
    expect(one.chat().isUploading).toBe(false);
  });
});
