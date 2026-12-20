/**
 * ADR-0080：useChatStream 瘦身為「發送前準備 + 委派 StreamRegistry」後的單元測試。
 *
 * 串流生命週期已下沉至 registry（見 StreamRegistry.test.tsx）；此處只驗證委派：
 * - handleSendStream 對既有 session → 呼叫 startStream 帶正確 sessionId/model/resolvedInput
 * - 無 active session → 先建新 session，再對新 session startStream
 * - handleStopGeneration → 呼叫 stopStream(activeSessionId)
 * - startStream 回 false（並發上限）→ toast 提示
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { renderHook, act } from '@testing-library/react';
import { useChatStream } from '@/hooks/useChatStream';
import * as ModelProvider from '@/lib/providers/ModelProvider';
import * as SessionProvider from '@/lib/providers/SessionListProvider';
import * as DebugProvider from '@/lib/providers/DebugProvider';
import * as StreamRegistry from '@/lib/providers/StreamRegistryProvider';
import * as connections from '@/lib/connections';
import { rememberEffort } from '@/lib/effort';
import { resolveMentions } from '@/lib/mentions';
import { toast } from 'sonner';
import { useTranslation } from 'react-i18next';

vi.mock('react-i18next', async (importOriginal) => ({
  ...await importOriginal<typeof import('react-i18next')>(),
  useTranslation: vi.fn(),
}));

vi.mock('@/lib/connections');
vi.mock('@/lib/mentions', () => ({
  resolveMentions: vi.fn(async (v: string, projectId?: string | null) => ({
    text: `resolved:${v}`, notAttached: projectId ? ['b.md'] : [],
  })),
}));
vi.mock('@/lib/providers/ModelProvider');
vi.mock('@/lib/providers/SessionListProvider');
vi.mock('@/lib/providers/DebugProvider');
vi.mock('@/lib/providers/StreamRegistryProvider');

const emptyTree = { messages: {}, currentId: null };

describe('useChatStream（委派 StreamRegistry）', () => {
  let startStream: ReturnType<typeof vi.fn>;
  let stopStream: ReturnType<typeof vi.fn>;
  let setSessions: ReturnType<typeof vi.fn>;
  let syncSession: ReturnType<typeof vi.fn>;
  let setActiveSessionId: ReturnType<typeof vi.fn<(id: string) => void>>;

  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(useTranslation).mockReturnValue({ t: (key: string) => key } as never);
    startStream = vi.fn().mockResolvedValue(true);
    syncSession = vi.fn().mockResolvedValue({ status: 'saved', representation: 'full', revision: 'created' });
    stopStream = vi.fn();
    setSessions = vi.fn();
    setActiveSessionId = vi.fn();

    vi.spyOn(ModelProvider, 'useModels').mockReturnValue({ selectedModel: 'gpt-4o' } as never);
    vi.spyOn(SessionProvider, 'useSessionList').mockReturnValue({
      sessions: [{ id: 'sess-1', messages: {}, title: 't', auth_level: 'Auto', active_skills: ['s1'] }],
      setSessions, syncSession,
      getSession: (id: string) => ({ id, agent_id: 'gpt-4o', auth_level: 'Auto', active_skills: ['s1'] }),
    } as never);
    vi.spyOn(DebugProvider, 'useDebug').mockReturnValue({
      setLastRequestPayload: vi.fn(), setIsSimulationMode: vi.fn(),
    } as never);
    vi.spyOn(StreamRegistry, 'useStreamRegistry').mockReturnValue({
      startStream, stopStream, getStream: vi.fn(), streamingSessionIds: [], activeCount: 0,
    } as never);
    vi.spyOn(connections, 'getActiveConnection').mockReturnValue({ protocol: 'openai' } as never);
    vi.spyOn(connections, 'getActiveProxyUrl').mockReturnValue('http://localhost:8000');
    vi.mocked(connections.captureRequestScope).mockReturnValue({ proxyOrigin: 'http://localhost:8000', authenticatedPrincipalId: 'a', authEpoch: 1 });
    vi.mocked(connections.isRequestScopeCurrent).mockReturnValue(true);
  });

  const opts = (activeSessionId = 'sess-1') => ({
    staticHistory: emptyTree, activeSessionId, setActiveSessionId, enqueueInstall: vi.fn(),
    enqueueAsk: vi.fn(),
  });

  it('既有 session：委派 startStream 帶正確 sessionId/model/resolvedInput/skills/effort', async () => {
    rememberEffort('sess-1', 'high');
    const { result } = renderHook(() => useChatStream(opts()));
    await act(async () => { await result.current.handleSendStream('hello', null); });

    expect(startStream).toHaveBeenCalledTimes(1);
    const arg = startStream.mock.calls[0][0];
    expect(arg.sessionId).toBe('sess-1');
    expect(arg.model).toBe('gpt-4o');
    expect(arg.resolvedInput).toBe('resolved:hello');
    expect(arg.userText).toBe('hello');
    expect(arg.authLevel).toBe('Auto');
    expect(arg.activeSkills).toEqual(['s1']);
    expect(arg.effort).toBe('high');
    rememberEffort('sess-1');
  });

  it.each([
    ['打字', { typed: true }, true], ['改了重送', { editedFrom: { id: 'u', text: 'x' } }, true],
    ['重新產生', { reuseUserId: 'u' }, true], ['點成品框', { origin: 'artifact', typed: true }, false], ['複製靈魂的話', {}, false],
  ])('@檔案 只看你寫的字：%s', async (_name, source, reads) => {
    const warn = vi.spyOn(toast, 'warning').mockReturnValue('toast-id');
    vi.spyOn(SessionProvider, 'useSessionList').mockReturnValue({
      sessions: [], setSessions, syncSession, getSession: (id: string) => ({ id, agent_id: 'gpt-4o', project_id: 'p1' }),
    } as never);
    const { result } = renderHook(() => useChatStream(opts()));
    await act(async () => { await result.current.handleSendStream('看 @a.md', null, undefined, undefined, undefined, source as never); });
    expect(resolveMentions).toHaveBeenLastCalledWith('看 @a.md', reads ? 'p1' : null);
    expect(warn).toHaveBeenCalledTimes(reads ? 1 : 0);
  });

  it('無 active session：先建新 session 再對其 startStream', async () => {
    const { result } = renderHook(() => useChatStream(opts('')));
    await act(async () => { await result.current.handleSendStream('hi', null); });

    expect(syncSession).toHaveBeenCalledTimes(1);
    expect(setSessions).not.toHaveBeenCalled();
    expect(setActiveSessionId).toHaveBeenCalled();
    const newId = setActiveSessionId.mock.calls[0][0];
    expect(startStream.mock.calls[0][0].sessionId).toBe(newId);
  });

  it('handleStopGeneration：委派 stopStream(activeSessionId)', () => {
    const { result } = renderHook(() => useChatStream(opts('sess-1')));
    act(() => { result.current.handleStopGeneration(); });
    expect(stopStream).toHaveBeenCalledWith('sess-1');
  });

  it('startStream 回 false：保留輸入，hook 不誤報所有失敗為額滿', async () => {
    startStream.mockResolvedValue(false);
    const warnSpy = vi.spyOn(toast, 'warning').mockImplementation((() => '') as never);
    const { result } = renderHook(() => useChatStream(opts()));
    const reset = vi.fn();
    await act(async () => { await result.current.handleSendStream('hello', null, undefined, reset); });
    expect(startStream).toHaveBeenCalledTimes(1);
    expect(reset).not.toHaveBeenCalled();
    expect(warnSpy).not.toHaveBeenCalled();
  });

  it('切換語言後仍將 admission 結果交給 registry，不重複提示或清輸入', async () => {
    const tA = (key: string) => `A:${key}`;
    const tB = (key: string) => `B:${key}`;
    vi.mocked(useTranslation).mockReturnValue({ t: tA } as never);
    startStream.mockResolvedValue(false);
    const warnSpy = vi.spyOn(toast, 'warning').mockReturnValue('toast-id');
    const stableOptions = opts();
    const { result, rerender } = renderHook(() => useChatStream(stableOptions));

    await act(async () => { await result.current.handleSendStream('hello', null); });
    expect(warnSpy).not.toHaveBeenCalled();

    vi.mocked(useTranslation).mockReturnValue({ t: tB } as never);
    rerender();
    await act(async () => { await result.current.handleSendStream('hello', null); });

    expect(warnSpy).not.toHaveBeenCalled();
    expect(startStream).toHaveBeenCalledTimes(2);
  });

  // e2e-hooks-flake：還不知道要用哪個模型就不送，有沒有開著對話都一樣；提示照模型清單的狀態分三種。
  describe('沒有選到模型時不送出', () => {
    let updateSession: ReturnType<typeof vi.fn>;

    const noModel = (modelsStatus: 'loading' | 'ready' | 'failed') => {
      vi.spyOn(ModelProvider, 'useModels').mockReturnValue({ selectedModel: '', modelsStatus } as never);
    };

    beforeEach(() => {
      updateSession = vi.fn().mockResolvedValue({ status: 'saved', representation: 'full', revision: 'r' });
      // 已開著、但還沒送過第一句（沒綁模型）的對話，例如剛按「新增對話」或「無痕對話」
      vi.spyOn(SessionProvider, 'useSessionList').mockReturnValue({
        sessions: [], setSessions, syncSession, updateSession,
        getSession: (id: string) => ({ id, messages: [], title: '新對話', updatedAt: 1 }),
      } as never);
    });

    it.each([
      ['loading', 'hooks.use_chat_stream.models_loading'],
      ['failed', 'hooks.use_chat_stream.models_unavailable'],
      ['ready', 'hooks.use_chat_stream.select_agent_first'],
    ] as const)('沒有對話、清單 %s：提示 %s，不建對話、不送、不清輸入框', async (status, key) => {
      noModel(status);
      const warnSpy = vi.spyOn(toast, 'warning').mockReturnValue('toast-id');
      const reset = vi.fn();
      const { result } = renderHook(() => useChatStream(opts('')));
      await act(async () => { await result.current.handleSendStream('hi', null, undefined, reset); });

      expect(warnSpy).toHaveBeenCalledWith(key);
      expect(setActiveSessionId).not.toHaveBeenCalled();
      expect(syncSession).not.toHaveBeenCalled();
      expect(startStream).not.toHaveBeenCalled();
      expect(reset).not.toHaveBeenCalled();
    });

    it.each(['loading', 'failed'] as const)('已經選好模型時、清單 %s：照樣送出（只看有沒有模型，不看清單）', async (modelsStatus) => {
      vi.spyOn(ModelProvider, 'useModels').mockReturnValue({ selectedModel: 'gpt-4o', modelsStatus } as never);
      const warnSpy = vi.spyOn(toast, 'warning').mockReturnValue('toast-id');
      const { result } = renderHook(() => useChatStream(opts('')));
      await act(async () => { await result.current.handleSendStream('hi', null); });

      expect(warnSpy).not.toHaveBeenCalled();
      expect(startStream).toHaveBeenCalledTimes(1);
      expect(startStream.mock.calls[0][0].model).toBe('gpt-4o');
    });

    it('已開著還沒綁模型的對話、清單還在載入：一樣擋下，不把空白模型寫進對話', async () => {
      noModel('loading');
      const warnSpy = vi.spyOn(toast, 'warning').mockReturnValue('toast-id');
      const { result } = renderHook(() => useChatStream(opts('sess-new')));
      await act(async () => { await result.current.handleSendStream('hi', null); });

      expect(warnSpy).toHaveBeenCalledWith('hooks.use_chat_stream.models_loading');
      expect(updateSession).not.toHaveBeenCalled();
      expect(syncSession).not.toHaveBeenCalled();
      expect(startStream).not.toHaveBeenCalled();
    });
  });
});
