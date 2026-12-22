/**
 * 按「繼續」的請求（ADR-0367）：只帶基底；成功回提示那則的編號，失敗回伺服器說的原因。
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { renderHook } from '@testing-library/react';
import { fetchTouka } from '@/lib/connections';
import { ERRORS } from '@/lib/error_codes';
import { useContinueTurn } from '../useContinueTurn';

vi.mock('@/lib/connections', () => ({
  getActiveProxyUrl: () => 'http://proxy.test',
  fetchTouka: vi.fn(),
}));

const reply = (status: number, body: unknown) => new Response(JSON.stringify(body), { status });
const call = () => renderHook(() => useContinueTurn()).result.current('s 1', 'rev-1', 'a');

describe('useContinueTurn', () => {
  beforeEach(() => vi.mocked(fetchTouka).mockReset());

  it('posts only the base and returns the prompt id', async () => {
    vi.mocked(fetchTouka).mockResolvedValueOnce(reply(200, {
      session_id: 's 1', user_parent_id: 'p1', persistence: { status: 'saved', representation: 'full', revision: 'rev-2' },
    }));
    expect(await call()).toEqual({ ok: true, userParentId: 'p1' });
    const [, path, init] = vi.mocked(fetchTouka).mock.calls[0];
    expect(path).toBe('/v1/ui/sessions/s%201/continue');
    expect(init?.method).toBe('POST');
    expect(JSON.parse(String(init?.body))).toEqual({ revision: 'rev-1', interrupted_node_id: 'a' });
  });

  it('reads a 409 refusal from the persistence result', async () => {
    vi.mocked(fetchTouka).mockResolvedValueOnce(reply(409, {
      persistence: { status: 'failed', error_code: ERRORS.SESSION_OLD_HOME_READ_ONLY.id },
    }));
    expect(await call()).toEqual({ ok: false, code: 'SESSION_OLD_HOME_READ_ONLY' });
  });

  it('reads a 403 from the error detail', async () => {
    vi.mocked(fetchTouka).mockResolvedValueOnce(reply(403, { detail: { code: 'AUTH_PERMISSION_DENIED' } }));
    expect(await call()).toEqual({ ok: false, code: 'AUTH_PERMISSION_DENIED' });
  });

  it('treats a 503 or a broken body as unknown', async () => {
    vi.mocked(fetchTouka).mockResolvedValueOnce(reply(503, {
      persistence: { status: 'unknown', error_code: ERRORS.SESSION_SAVE_FAILED.id },
    }));
    expect(await call()).toEqual({ ok: false, code: 'SESSION_SAVE_FAILED' });
    vi.mocked(fetchTouka).mockResolvedValueOnce(reply(200, { user_parent_id: 42 }));
    expect(await call()).toEqual({ ok: false, code: 'SESSION_SAVE_FAILED' });
    vi.mocked(fetchTouka).mockRejectedValueOnce(new Error('offline'));
    expect(await call()).toEqual({ ok: false, code: 'SESSION_SAVE_FAILED' });
  });
});
