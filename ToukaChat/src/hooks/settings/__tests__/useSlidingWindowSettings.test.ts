/**
 * 自動想起的開關（ADR-0385）：只在他這次真的動過時才送。先開著的舊分頁存別的設定，
 * 不會把舊的選擇存回去；讀不到設定時不知道現在是開還是關，也不送。
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { act, renderHook, waitFor } from '@testing-library/react';

vi.mock('@/lib/connections', () => ({ fetchTouka: vi.fn(), getActiveProxyUrl: () => 'http://x' }));
vi.mock('@/lib/error_handler', async (importOriginal) => ({
  ...await importOriginal<typeof import('@/lib/error_handler')>(), logSSOTError: vi.fn(),
}));

import { fetchTouka } from '@/lib/connections';
import { useSlidingWindowSettings } from '../useSlidingWindowSettings';

const server = { config: {} as Record<string, unknown>, sent: [] as Record<string, unknown>[], down: false };

beforeEach(() => {
  Object.assign(server, {
    config: {
      enabled: true, keep_rounds: 30, recall_enabled: true, recall_unavailable: true,
      notes_in_view_enabled: false, notes_in_view_chars: 4500,
    },
    sent: [], down: false,
  });
  vi.mocked(fetchTouka).mockImplementation(async (_origin, _path, init) => {
    if (init?.method !== 'POST') {
      return server.down ? new Response('{}', { status: 500 }) : new Response(JSON.stringify(server.config));
    }
    server.sent.push(JSON.parse(String(init.body)));
    Object.assign(server.config, server.sent.at(-1));
    return new Response(JSON.stringify({ status: 'success', config: server.config }));
  });
});

async function opened() {
  const { result } = renderHook(() => useSlidingWindowSettings());
  await waitFor(() => expect(result.current.loading).toBe(false));
  return result;
}

describe('useSlidingWindowSettings', () => {
  it('keeps the recall state apart from what gets saved', async () => {
    const result = await opened();
    expect(result.current.recall).toEqual({ enabled: true, unavailable: true });
    expect(result.current.config).toMatchObject({ enabled: true, keep_rounds: 30 });
    server.config.recall_enabled = false; // 別的分頁關掉了
    await act(() => result.current.saveConfig({ ...result.current.config, enabled: false }));
    expect(server.sent[0]).toMatchObject({ enabled: false, keep_rounds: 30 });
    expect(server.sent[0]).not.toHaveProperty('recall_enabled');
    expect(server.sent[0]).not.toHaveProperty('recall_unavailable');
    expect(result.current.recall.enabled).toBe(false); // 存完看到的是現在真正的狀態
  });

  it('sends the switch when it was touched, once', async () => {
    const result = await opened();
    await act(() => result.current.saveConfig({ ...result.current.config, recall_enabled: false }));
    expect(server.sent[0]).toHaveProperty('recall_enabled', false);
    await act(() => result.current.saveConfig(result.current.config));
    expect(server.sent[1]).not.toHaveProperty('recall_enabled');
  });

  it('does not know, and does not send, when the settings cannot be read', async () => {
    server.down = true;
    const result = await opened();
    expect(result.current.recall).toEqual({ unavailable: false });
    expect(result.current.notes).toEqual({});
    await act(() => result.current.saveConfig(result.current.config));
    expect(server.sent[0]).not.toHaveProperty('recall_enabled');
    expect(server.sent[0]).not.toHaveProperty('notes_in_view_enabled');
    expect(server.sent[0]).not.toHaveProperty('notes_in_view_chars');
  });

  it('keeps the notes switch and its number apart too, and sends each only when touched', async () => {
    const result = await opened();
    expect(result.current.notes).toEqual({ enabled: false, chars: 4500 });
    await act(() => result.current.saveConfig(result.current.config));
    expect(server.sent[0]).not.toHaveProperty('notes_in_view_enabled');
    expect(server.sent[0]).not.toHaveProperty('notes_in_view_chars');
    await act(() => result.current.saveConfig({ ...result.current.config, notes_in_view_enabled: true }));
    expect(server.sent[1]).toHaveProperty('notes_in_view_enabled', true);
    expect(server.sent[1]).not.toHaveProperty('notes_in_view_chars');
    expect(result.current.notes).toEqual({ enabled: true, chars: 4500 });
  });
});
