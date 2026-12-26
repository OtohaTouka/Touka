/**
 * HAX G17 加固（批2 ⑤a）：無痕旗標來源不得依賴 sessions 清單（wipe 競態防護）。
 *
 * 根因：無痕 session 僅存於前端記憶體（syncSession 依 ADR-0086 永不落盤），而
 * refreshSessions 是整批覆蓋——任何刷新都會把無痕 session 從清單洗掉。舊版
 * handleSendStream 發送時從 `sessions.find(...)` 回查 incognito 旗標，session 被洗掉
 * 時查到 undefined → 該則訊息以「一般模式」送出 → 後端零殘留閘門（記憶寫入/soul
 * 載入）全部失守（隱私缺口）。
 *
 * 修法：ChatProvider 於 handleNewSession「誕生即登記」無痕 id（ref Set），經
 * `isIncognitoSession` 兜底查詢傳入 useChatStream——旗標來源 = 清單 ∪ 誕生登記。
 */
import React from 'react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { renderHook, act } from '@testing-library/react';
import { toast } from 'sonner';
import { useChatStream } from '../useChatStream';
import i18n from '@/lib/i18n';
import { ToukaApiError } from '@/lib/error_handler';
import type { Session } from '@/lib/types';
import type { StartStreamParams } from '@/lib/providers/StreamRegistryProvider';

const h = vi.hoisted(() => ({
  startStream: vi.fn<(params: StartStreamParams) => Promise<boolean>>(),
  sessions: [] as Session[],
  save: vi.fn(), current: true, model: 'gemini-2.5-flash',
  mentions: { notAttached: [] as string[], onComputer: false },
}));

vi.mock('@/lib/providers/ModelProvider', () => ({
  useModels: () => ({ selectedModel: h.model }),
}));
vi.mock('@/lib/providers/SessionListProvider', () => ({
  useSessionList: () => ({ sessions: h.sessions,
    getSession: (id: string) => h.sessions.find(session => session.id === id),
    setSessions: (action: React.SetStateAction<Session[]>) => {
      if (typeof action === 'function') { action(h.sessions); h.sessions = action(h.sessions); } else h.sessions = action;
    },
    syncSession: (session: Session) => { h.sessions = [session, ...h.sessions.filter(item => item.id !== session.id)]; return h.save(session); },
    updateSession: (id: string, change: (session: Session) => Session) => {
      const current = h.sessions.find(session => session.id === id)!;
      const next = change(current);
      expect(change(current)).toEqual(next);
      h.sessions = h.sessions.map(session => session.id === id ? next : session);
      return h.save(next);
    },
  }),
}));
vi.mock('@/lib/providers/DebugProvider', () => ({
  useDebug: () => ({ setLastRequestPayload: vi.fn(), setIsSimulationMode: vi.fn() }),
}));
vi.mock('@/lib/providers/StreamRegistryProvider', () => ({
  useStreamRegistry: () => ({ startStream: h.startStream, stopStream: vi.fn() }),
}));
vi.mock('@/lib/mentions', async (original) => ({
  ...(await original<typeof import('@/lib/mentions')>()), resolveMentions: async (text: string) => ({ text, ...h.mentions }),
}));
const store = vi.hoisted(() => vi.fn());
vi.mock('@/lib/chat/uploadFile', () => ({ storeAttachment: store }));
vi.mock('@/lib/connections', () => ({ getActiveConnection: () => ({}), getActiveProxyUrl: () => 'http://x',
  captureRequestScope: () => ({}), isRequestScopeCurrent: () => h.current }));

function renderStream(activeSessionId: string, isIncognitoSession?: (id: string) => boolean) {
  return renderHook(() =>
    useChatStream({
      staticHistory: { messages: {}, currentId: null },
      activeSessionId,
      setActiveSessionId: vi.fn(),
      enqueueInstall: vi.fn(),
      enqueueAsk: vi.fn(),
      isIncognitoSession,
    }),
  );
}

describe('useChatStream 無痕旗標來源（HAX G17 wipe 競態防護）', () => {
  beforeEach(() => {
    h.startStream.mockClear();
    h.startStream.mockResolvedValue(true);
    h.save.mockReset().mockImplementation(async (session: Session) => session.incognito
      ? { status: 'skipped', reason: 'incognito' } : { status: 'saved', representation: 'full', revision: 'r1' });
    h.current = true;
    store.mockReset().mockImplementation(async attachment => attachment);
    h.model = 'gemini-2.5-flash';
    h.mentions = { notAttached: [], onComputer: false };
    h.sessions = [];
    window.localStorage.clear();
  });

  it('無痕 session 在清單中 → incognito: true（基線）', async () => {
    h.sessions = [
      { id: 'session-1', title: '無痕對話', messages: [], updatedAt: 1, incognito: true },
    ];
    const { result } = renderStream('session-1');

    await act(async () => { await result.current.handleSendStream('hi', null); });

    expect(h.startStream).toHaveBeenCalledWith(expect.objectContaining({ incognito: true }));
  });

  it('無痕 session 已被 refresh 洗掉（不在清單）→ 誕生登記兜底，incognito 仍為 true', async () => {
    h.sessions = []; // refreshSessions 整批覆蓋後，無痕 session 消失
    const { result } = renderStream('session-1', (id) => id === 'session-1');

    await act(async () => { await result.current.handleSendStream('hi', null); });

    expect(h.startStream).toHaveBeenCalledWith(expect.objectContaining({ incognito: true }));
  });

  it.each(['記下模型時', '讀檔時'])('送出途中清單被洗掉（%s）→ incognito 仍為 true', async (when) => {
    h.sessions = [{ id: 'session-1', title: '無痕對話', messages: [], updatedAt: 1, incognito: true }];
    const wash = () => { h.sessions = []; };
    if (when === '讀檔時') store.mockImplementation(async attachment => { wash(); return attachment; });
    else h.save.mockImplementation(async () => { wash(); return { status: 'skipped', reason: 'incognito' }; });
    const { result } = renderStream('session-1', (id) => id === 'session-1');

    await act(async () => { await result.current.handleSendStream('hi', null); });

    expect(h.sessions).toEqual([]);
    expect(h.startStream).toHaveBeenCalledWith(expect.objectContaining({ incognito: true }));
  });

  it('一般 session 不在清單、登記也查無 → 不推測存在或自動重建', async () => {
    h.sessions = [];
    const { result } = renderStream('session-2', () => false);

    await act(async () => { await result.current.handleSendStream('hi', null); });

    expect(h.startStream).not.toHaveBeenCalled();
  });
  it('建立保存未知時不送模型，也不清輸入', async () => {
    h.save.mockResolvedValue({ status: 'unknown', error_code: 1302 });
    const { result } = renderStream('');
    const reset = vi.fn();
    await act(async () => { await result.current.handleSendStream('draft', null, undefined, reset); });
    expect(h.startStream).not.toHaveBeenCalled();
    expect(reset).not.toHaveBeenCalled();
  });
  it('綁定 agent 的純操作只保存一次，等待結果才送模型與清輸入', async () => {
    h.sessions = [{ id: 's1', title: 's1', messages: [], updatedAt: 1 }];
    let finish!: (value: unknown) => void;
    h.save.mockReturnValue(new Promise(resolve => { finish = resolve; }));
    const { result } = renderStream('s1');
    const reset = vi.fn();
    let pending!: Promise<void>;
    act(() => { pending = result.current.handleSendStream('draft', null, undefined, reset); });
    await act(async () => {});
    const early = { start: h.startStream.mock.calls.length, reset: reset.mock.calls.length, save: h.save.mock.calls.length };
    await act(async () => { finish({ status: 'saved', representation: 'full', revision: 'r1' }); await pending; });
    expect(early).toEqual({ start: 0, reset: 0, save: 1 });
    expect(h.startStream).toHaveBeenCalledTimes(1);
    expect(reset).toHaveBeenCalledTimes(1);
  });
  it('hook 擋下時把送出的對話 id 交給呼叫端（ADR-0292）', async () => {
    h.sessions = [{ id: 's1', title: 's1', messages: [], updatedAt: 1, agent_id: 'agent' }];
    const { result } = renderStream('s1');
    const blocked = vi.fn();
    await act(async () => { await result.current.handleSendStream('draft', null, undefined, vi.fn(), blocked); });
    h.startStream.mock.calls[0][0].onHookBlocked?.(true);
    expect(blocked).toHaveBeenCalledWith('s1', true);
  });
  it('點擊送出（ADR-0348 修訂 B2）帶 skipArtifactChecks；平常不帶', async () => {
    h.sessions = [{ id: 's1', title: 's1', messages: [], updatedAt: 1, agent_id: 'agent' }];
    const { result } = renderStream('s1');
    await act(async () => { await result.current.handleSendStream('typed', null); });
    await act(async () => { await result.current.handleSendStream('touch', null, undefined, undefined, undefined, { skipArtifactChecks: true, origin: 'touch' }); });
    expect(h.startStream.mock.calls.map(([p]) => [p.userText, p.skipArtifactChecks, p.origin])).toEqual([
      ['typed', undefined, undefined], ['touch', true, 'touch'],
    ]);
  });
  it.each([
    ['一般對話', {}, 'Fay', 'no_mention'],
    ['無痕', { incognito: true }, 'Fay', 'no_mention_apart'],
    ['這一輪換成群聊', { agent_id: 'Fay' }, 'ToukaGroup', 'no_mention_apart'],
    ['這一輪從群聊換回靈魂', { agent_id: 'ToukaGroup' }, 'Fay', 'no_mention'],
  ])('專案在電腦上，沒附上檔案時說為什麼：%s', async (_name, session, model, why) => {
    const warned = vi.spyOn(toast, 'warning').mockReturnValue('');
    h.model = model;
    h.mentions = { notAttached: ['a.md', 'b.md'], onComputer: true };
    h.sessions = [{ id: 's1', title: 's1', messages: [], updatedAt: 1, ...session }];
    const { result } = renderStream('s1');
    await act(async () => { await result.current.handleSendStream('看 @a.md @b.md', null); });
    expect(warned.mock.calls).toEqual([[i18n.t('projects.place.not_attached', { files: 'a.md, b.md' }) + i18n.t(`projects.place.${why}`)]]);
    expect(h.startStream).toHaveBeenCalledTimes(1);
    warned.mockRestore();
  });

  describe('選好的文件送出時才存', () => {
    const picked = { type: 'file_ref', url: '', name: 'a.pdf', file: new File(['x'], 'a.pdf') };
    const saved = { type: 'file_ref', url: '', name: 'a.pdf', relpath: 'outputs/uploads/s1/a.pdf' };

    it('對話先綁好這一輪的靈魂才存，存好的那份進這一輪', async () => {
      h.model = 'Fay';
      h.sessions = [{ id: 's1', title: 's1', messages: [], updatedAt: 1 }];
      store.mockImplementation(async () => { expect(h.sessions[0].agent_id).toBe('Fay'); return saved; });
      const { result } = renderStream('s1');
      const reset = vi.fn();
      await act(async () => { await result.current.handleSendStream('讀這份', picked, undefined, reset); });
      expect(h.save).toHaveBeenCalledTimes(1);
      expect(store.mock.calls).toEqual([[picked, 's1']]);
      expect(h.startStream.mock.calls[0][0].attachment).toBe(saved);
      expect(reset).toHaveBeenCalledTimes(1);
    });

    it.each([['存好了', true], ['沒存成', false]])('上傳中說得出來（%s），結束就不是了；沒有檔的不算', async (_name, ok) => {
      const failed = vi.spyOn(toast, 'error').mockReturnValue('');
      h.sessions = [{ id: 's1', title: 's1', messages: [], updatedAt: 1, agent_id: 'agent' }];
      let finish!: () => void;
      store.mockImplementation(() => new Promise((resolve, reject) => { finish = () => (ok ? resolve(saved) : reject(new Error('x'))); }));
      const { result } = renderStream('s1');
      let pending!: Promise<void>;
      act(() => { pending = result.current.handleSendStream('讀這份', picked); });
      await act(async () => {});
      expect(result.current.isUploading).toBe(true);
      await act(async () => { finish(); await pending; });
      expect(result.current.isUploading).toBe(false);
      act(() => { pending = result.current.handleSendStream('只有字', null); });
      await act(async () => {});
      expect(result.current.isUploading).toBe(false);
      await act(async () => { finish(); await pending; });
      failed.mockRestore();
    });

    it.each([
      ['連不上', new TypeError('Failed to fetch'), 'failed'],
      ['不收這種檔', new ToukaApiError('', 422, 'UPLOAD_UNSUPPORTED_TYPE'), 'unsupported_type'],
      ['太大或放滿了', new ToukaApiError('', 413, 'UPLOAD_TOO_LARGE'), 'too_large'],
    ])('存不成（%s）：不送、說原因與怎麼辦、字和檔都留著；再按一次可以重試', async (_name, error, why) => {
      const failed = vi.spyOn(toast, 'error').mockReturnValue('');
      h.sessions = [{ id: 's1', title: 's1', messages: [], updatedAt: 1, agent_id: 'agent' }];
      store.mockRejectedValueOnce(error).mockResolvedValueOnce(saved);
      const { result } = renderStream('s1');
      const reset = vi.fn();
      const send = () => act(async () => { await result.current.handleSendStream('讀這份', picked, undefined, reset); });
      await send();
      expect(i18n.exists(`error.upload.${why}`)).toBe(true);
      expect(failed.mock.calls).toEqual([[i18n.t(`error.upload.${why}`)]]);
      expect(h.startStream).not.toHaveBeenCalled();
      expect(reset).not.toHaveBeenCalled();
      await send();
      expect(h.startStream).toHaveBeenCalledTimes(1);
      failed.mockRestore();
    });

    it.each([
      ['在清單裡', [{ id: 's1', title: '無痕對話', messages: [], updatedAt: 1, incognito: true }]],
      ['清單重抓後不見了，只剩登記', []],
    ])('無痕對話（%s）不存檔：不上傳、不送、說為什麼，字和檔都留著', async (_name, sessions) => {
      const warned = vi.spyOn(toast, 'warning').mockReturnValue('');
      h.sessions = sessions;
      const { result } = renderStream('s1', id => id === 's1');
      const reset = vi.fn();
      const send = (attachment: typeof picked | null) =>
        act(async () => { await result.current.handleSendStream('讀這份', attachment, undefined, reset); });
      await send(picked);
      expect(warned.mock.calls).toEqual([[i18n.t('chat.chat_area.upload_incognito')]]);
      expect(store).not.toHaveBeenCalled();
      expect(h.startStream).not.toHaveBeenCalled();
      expect(reset).not.toHaveBeenCalled();
      await send(null); // 拿掉附件就送得出去
      expect(h.startStream).toHaveBeenCalledTimes(1);
      warned.mockRestore();
    });
  });

  it('registry 回報未啟動時保留輸入', async () => {
    h.sessions = [{ id: 's1', title: 's1', messages: [], updatedAt: 1, agent_id: 'agent' }];
    h.startStream.mockResolvedValue(false);
    const { result } = renderStream('s1');
    const reset = vi.fn();
    await act(async () => { await result.current.handleSendStream('draft', null, undefined, reset); });
    expect(reset).not.toHaveBeenCalled();
  });
});
