/**
 * ADR-0348 修訂 B2：ChatProvider 接上點擊的送出口——你自己送出成功才把連續點擊次數歸零、送出進行中涵蓋 handleSend，
 * 開放的家對話裡 `sendFixed` 走 handleSendStream（不帶附件、不動輸入框、不附預覽結果）。骨架同 artifactWiring。
 */
import React from 'react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { renderHook, act } from '@testing-library/react';

const h = vi.hoisted(() => ({ started: true, sendStream: vi.fn() }));
vi.mock('@/hooks/useArtifacts', () => ({
  useArtifacts: Object.assign(() => ({}), { getState: () => ({ setManuallyClosed: vi.fn() }) }),
}));
vi.mock('@/hooks/useArtifactExtractor', () => ({ useArtifactExtractor: () => ({ processStreamChunk: vi.fn(), finalizeStream: vi.fn() }) }));
// 家對話的形象（ADR-0351 PR 4）另外測（useAvatarSync.test.ts）
vi.mock('@/hooks/useAvatarSync', () => ({ useAvatarSync: () => {} }));
vi.mock('@/hooks/useChatStream', () => ({ useChatStream: () => ({ handleSendStream: h.sendStream, handleStopGeneration: vi.fn() }) }));
vi.mock('../ModelProvider', () => ({ useModels: () => ({ availableModels: [], selectedModel: 'Soul', setSelectedModel: vi.fn() }) }));
const sessions = [{ id: 's1', title: 's1', messages: {}, updatedAt: 1, is_home: true, agent_id: 'Soul', auth_level: 'Manual' }];
vi.mock('../SessionListProvider', () => ({ useSessionList: () => ({ sessions, setSessions: vi.fn(), syncSession: vi.fn(), refreshSessions: vi.fn() }) }));
vi.mock('../StreamRegistryProvider', () => ({ useStreamRegistry: () => ({ getStream: () => undefined, streamingSessionIds: [], checkSessionStream: vi.fn() }) }));
vi.mock('react-i18next', () => ({ useTranslation: () => ({ t: (k: string) => k }) }));
vi.mock('../../connections', () => ({ getActiveProxyUrl: () => 'http://x', fetchTouka: vi.fn() }));
vi.mock('sonner', () => ({ toast: { info: vi.fn(), error: vi.fn(), success: vi.fn() } }));

import { ChatProvider, useChat } from '../ChatProvider';
import { useChatTouchPort } from '@/hooks/useChatTouchPort';

const wrapper = ({ children }: { children: React.ReactNode }) => <ChatProvider>{children}</ChatProvider>;

beforeEach(() => {
  h.started = true;
  h.sendStream.mockReset().mockImplementation(async (_text: string, _att: unknown, _parent: unknown, onStarted?: () => void) => {
    expect(useChatTouchPort.getState().inFlight).toBe(1); // 送出進行中涵蓋到 startStream 回來
    if (h.started) onStarted?.();
  });
  useChatTouchPort.setState({ streak: 4, inFlight: 0 });
});

describe('ChatProvider 點擊送出口（ADR-0348 修訂 B2）', () => {
  it('你自己送出成功才歸零連續點擊次數；沒送出去不歸零；送完收回送出進行中', async () => {
    const { result } = renderHook(() => useChat(), { wrapper });
    act(() => { result.current.setActiveSessionId('s1'); });
    h.started = false;
    await act(async () => { await result.current.handleSend('hi'); });
    expect(useChatTouchPort.getState()).toMatchObject({ streak: 4, inFlight: 0 });
    h.started = true;
    await act(async () => { await result.current.handleSend('hi'); });
    expect(useChatTouchPort.getState()).toMatchObject({ streak: 0, inFlight: 0 });
  });

  it('開放的家對話：sendFixed 走 handleSendStream，不帶附件、不動輸入框、不附預覽結果', async () => {
    const { result } = renderHook(() => useChat(), { wrapper });
    act(() => { result.current.setActiveSessionId('s1'); result.current.setInputValue('草稿'); });
    expect(useChatTouchPort.getState().touchAllowed).toBe(true);
    await act(async () => { expect(useChatTouchPort.getState().sendFixed?.('s1', '（摸了摸妳的頭）')).toBe(true); });
    expect(h.sendStream).toHaveBeenCalledWith('（摸了摸妳的頭）', null, undefined, undefined, undefined, { skipArtifactChecks: true });
    expect(result.current.inputValue).toBe('草稿');
  });
});
