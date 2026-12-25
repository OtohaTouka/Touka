/**
 * Step3ApiKeys（精靈金鑰輸入，#4 批次 1）—— 安全：永不回填既有金鑰。
 * root-cause-C：apply 失敗（res.ok=false 或 throw）時不得默默前進，須顯示錯誤並停在本步。
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import React from 'react';
import { Step3ApiKeys } from '../Step3ApiKeys';
import type { SetupStatus } from '@/hooks/useSetupStatus';
import { PROVIDER_KEYS } from '@/lib/providerKeys';
import { fetchTouka } from '@/lib/connections';
import { logSSOTError } from '@/lib/error_handler';

vi.mock('@/lib/connections', () => ({
  getActiveProxyUrl: vi.fn(() => 'http://localhost:8000'),
  fetchTouka: vi.fn(),
}));
vi.mock('@/lib/error_handler', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/error_handler')>()),
  logSSOTError: vi.fn(),
}));

const status: SetupStatus = {
  dispatch_token_is_default: false,
  auth_secret_persisted: true,
  api_keys_configured: ['anthropic'], // 已設定者亦不得回填
  is_admin_temp_password: false,
  data_path_is_default: false,
  workspace_root_is_default: false,
  embedding_model: 'all-MiniLM-L6-v2',
};

describe('Step3ApiKeys 精靈金鑰輸入（永不回填＋不吞失敗）', () => {
  beforeEach(() => vi.clearAllMocks());

  it('所有輸入框一律留空（含已設定的 anthropic）', () => {
    render(<Step3ApiKeys status={status} onNext={vi.fn()} />);
    const pwds = document.querySelectorAll('input[type="password"]');
    expect(pwds.length).toBe(PROVIDER_KEYS.length);
    for (const el of Array.from(pwds)) {
      expect((el as HTMLInputElement).value).toBe('');
    }
  });

  it('有輸入且成功 → POST /v1/config/env 後 onNext', async () => {
    (fetchTouka as ReturnType<typeof vi.fn>).mockResolvedValue({ ok: true, json: () => Promise.resolve({}) });
    const onNext = vi.fn();
    render(<Step3ApiKeys status={status} onNext={onNext} />);
    const pwds = document.querySelectorAll('input[type="password"]');
    // index 1 = openai（PROVIDER_KEYS 順序：anthropic, openai, ...）
    fireEvent.change(pwds[1], { target: { value: 'sk-openai' } });
    fireEvent.click(screen.getByRole('button'));
    await waitFor(() => expect(onNext).toHaveBeenCalledOnce());
    expect(fetchTouka).toHaveBeenCalledWith(
      'http://localhost:8000',
      '/v1/config/env',
      expect.objectContaining({ method: 'POST' }),
    );
  });

  it('有輸入但套用失敗（res.ok=false）→ 不前進並顯示 detail', async () => {
    (fetchTouka as ReturnType<typeof vi.fn>).mockResolvedValue({
      ok: false,
      json: () => Promise.resolve({ detail: '沒有權限' }),
    });
    const onNext = vi.fn();
    render(<Step3ApiKeys status={status} onNext={onNext} />);
    const pwds = document.querySelectorAll('input[type="password"]');
    fireEvent.change(pwds[1], { target: { value: 'sk-openai' } });
    fireEvent.click(screen.getByRole('button'));
    expect(await screen.findByText('沒有權限')).toBeInTheDocument();
    expect(onNext).not.toHaveBeenCalled();
  });

  it.each([
    // FastAPI 擋下請求時 detail 是清單，裡面還有送出的金鑰：直接放上畫面會整頁空白
    ['值被擋下', [{ type: 'value_error', loc: ['body', 'settings'], msg: 'Value error', input: { OPENAI_API_KEY: 'sk-secret # x' } }],
      '值不能有 $、空白後面的 #、換行，不能用引號或「# 」開頭，'
      + '前後也不能有全形空白之類的特殊空白，所以沒有存檔。'],
    ['後端的結構化錯誤', { code: 'SYSTEM_ERROR', message: '系統發生錯誤' }, '系統發生錯誤'],
    ['沒有說明', undefined, '金鑰儲存失敗'],
  ])('%s：畫面說得出原因、不前進、不顯示金鑰', async (_name, detail, expected) => {
    (fetchTouka as ReturnType<typeof vi.fn>).mockResolvedValue({ ok: false, json: () => Promise.resolve({ detail }) });
    const onNext = vi.fn();
    render(<Step3ApiKeys status={status} onNext={onNext} />);
    fireEvent.change(document.querySelectorAll('input[type="password"]')[1], { target: { value: 'sk-secret # x' } });
    fireEvent.click(screen.getByRole('button'));
    expect(await screen.findByText(expected)).toBeInTheDocument();
    expect(document.body.textContent).not.toContain('sk-secret');
    expect(onNext).not.toHaveBeenCalled();
  });

  /** PROVIDER_KEYS 的順序：0 是 Anthropic、1 是 OpenAI。 */
  function fill(index: number, value: string) {
    const box = document.querySelectorAll('input[type="password"]')[index];
    fireEvent.change(box, { target: { value } });
  }

  it('換了去處要重填金鑰：說出是哪一把，用使用者的語言，不前進', async () => {
    const detail = { code: 'SECRET_REENTRY_REQUIRED', message: 'English', names: 'OPENAI_API_KEY' };
    const refused = new Response(JSON.stringify({ detail }), { status: 409 });
    vi.mocked(fetchTouka).mockResolvedValue(refused);
    const onNext = vi.fn();
    render(<Step3ApiKeys status={status} onNext={onNext} />);
    fill(1, 'made-up');
    fireEvent.click(screen.getByRole('button'));
    await screen.findByText(/^「OPENAI_API_KEY」的網址.*這次沒有存檔。$/);
    expect(onNext).not.toHaveBeenCalled();
  });

  /** 填第 index 格並按下按鈕；後端回 key_probe。 */
  function saveWithProbe(key_probe: unknown, onNext: () => void, ...indexes: number[]) {
    const body = JSON.stringify({ key_probe });
    vi.mocked(fetchTouka).mockImplementation(async () => new Response(body));
    render(<Step3ApiKeys status={{ ...status, api_keys_configured: [] }} onNext={onNext} />);
    for (const index of indexes) fill(index, 'made-up');
    fireEvent.click(screen.getByRole('button', { name: '儲存並繼續' }));
  }

  it('存好了但要重建容器才開始用：說是哪一家，再按一次就到下一步、不重送', async () => {
    const onNext = vi.fn();
    const TAVILY = PROVIDER_KEYS.findIndex((p) => p.id === 'tavily');
    const probe = { ANTHROPIC_API_KEY: 'valid', OPENAI_API_KEY: 'pending_restart' };
    saveWithProbe(probe, onNext, 0, 1, TAVILY);
    const notice = await screen.findByRole('status');
    expect(notice.textContent).toMatch(/^OpenAI: 已存檔，但還沒開始用：.*也寫進 \.env。$/);
    expect(onNext).not.toHaveBeenCalled();
    // 存好的三把都算已設定，輸入框清空
    expect(screen.getAllByText('已設定')).toHaveLength(3);
    for (const el of Array.from(document.querySelectorAll('input'))) expect(el.value).toBe('');

    fireEvent.click(screen.getByRole('button', { name: '繼續' }));
    expect(onNext).toHaveBeenCalledOnce();
    expect(fetchTouka).toHaveBeenCalledOnce();
  });

  it('看到說明後再填另一把：只送新填的那一把', async () => {
    const onNext = vi.fn();
    saveWithProbe({ OPENAI_API_KEY: 'pending_restart' }, onNext, 1);
    await screen.findByRole('status');
    vi.mocked(fetchTouka).mockImplementation(async () =>
      new Response(JSON.stringify({ key_probe: { ANTHROPIC_API_KEY: 'valid' } })));
    fill(0, 'made-up-2');
    fireEvent.click(screen.getByRole('button', { name: '儲存並繼續' }));
    await waitFor(() => expect(onNext).toHaveBeenCalledOnce());
    const sent = vi.mocked(fetchTouka).mock.calls[1][2] as RequestInit;
    const { settings } = JSON.parse(sent.body as string);
    expect(settings).toEqual({ ANTHROPIC_API_KEY: 'made-up-2' });
  });

  it.each([
    [{ OPENAI_API_KEY: 'valid' }], [{ OPENAI_API_KEY: 'unverified' }],
    [{ OPENAI_API_KEY: 'invalid:401' }], [null], [undefined],
  ])('其他結果（%o）：和以前一樣直接到下一步', async (key_probe) => {
    const onNext = vi.fn();
    saveWithProbe(key_probe, onNext, 1);
    await waitFor(() => expect(onNext).toHaveBeenCalledOnce());
    expect(screen.queryByRole('status')).toBeNull();
  });

  it('存好了、回應的內容讀不懂：還是到下一步，不說成失敗', async () => {
    vi.mocked(fetchTouka).mockResolvedValue(new Response('not json'));
    const onNext = vi.fn();
    render(<Step3ApiKeys status={status} onNext={onNext} />);
    fill(1, 'made-up');
    fireEvent.click(screen.getByRole('button'));
    await waitFor(() => expect(onNext).toHaveBeenCalledOnce());
  });

  it('網路錯誤（throw）→ 不前進並記錄 SSOT 錯誤', async () => {
    (fetchTouka as ReturnType<typeof vi.fn>).mockRejectedValue(new Error('network down'));
    const onNext = vi.fn();
    render(<Step3ApiKeys status={status} onNext={onNext} />);
    const pwds = document.querySelectorAll('input[type="password"]');
    fireEvent.change(pwds[1], { target: { value: 'sk-openai' } });
    fireEvent.click(screen.getByRole('button'));
    await waitFor(() => expect(logSSOTError).toHaveBeenCalled());
    expect(onNext).not.toHaveBeenCalled();
  });

  it('無輸入 → 直接 onNext（不 POST）', () => {
    const onNext = vi.fn();
    render(<Step3ApiKeys status={status} onNext={onNext} />);
    fireEvent.click(screen.getByRole('button'));
    expect(fetchTouka).not.toHaveBeenCalled();
    expect(onNext).toHaveBeenCalledOnce();
  });
});
