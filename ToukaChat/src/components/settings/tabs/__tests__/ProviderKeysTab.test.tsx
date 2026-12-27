/**
 * ProviderKeysTab —— 安全回歸測試（#1）。
 *
 * 資安要求：分頁**永遠拿不到也不顯示既有金鑰**（hook 只暴露 set/unset boolean），輸入框一律
 * 留空；儲存只送有輸入的鍵。
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import React from 'react';
import { ProviderKeysTab } from '../ProviderKeysTab';
import { errorMsg } from '@/lib/error_handler';
import { PROVIDER_KEYS } from '@/lib/providerKeys';

const mockSaveKeys = vi.fn().mockResolvedValue(true);
const mockClearKey = vi.fn().mockResolvedValue(true);
const mockHook = {
  // 即使某些已設定（true），也只有 boolean——無真值可洩漏
  statuses: {
    ANTHROPIC_API_KEY: true,
    OPENAI_API_KEY: false,
    GEMINI_API_KEY: false,
    GROK_API_KEY: false,
    TAVILY_API_KEY: false,
  },
  loading: false,
  saving: false,
  lastProbe: null as Record<string, string> | null,
  fetchStatuses: vi.fn(),
  saveKeys: mockSaveKeys,
  clearKey: mockClearKey,
};

vi.mock('@/hooks/settings/useProviderKeySettings', () => ({
  useProviderKeySettings: () => mockHook,
}));

// 清除金鑰走確認框：此處自動確認。
vi.mock('@/hooks/useConfirmToast', () => ({
  useConfirmToast: () => ({
    confirmToast: (_m: string, onConfirm: () => void) => { onConfirm(); },
  }),
}));

describe('ProviderKeysTab（金鑰永不外露於表單）', () => {
  beforeEach(() => { vi.clearAllMocks(); mockHook.lastProbe = null; });

  it('所有金鑰輸入框預設一律留空（已設定者亦然）', () => {
    render(<ProviderKeysTab />);
    const pwds = document.querySelectorAll('input[type="password"]');
    expect(pwds.length).toBe(PROVIDER_KEYS.length);
    for (const el of Array.from(pwds)) {
      expect((el as HTMLInputElement).value).toBe('');
    }
  });

  it('儲存只送有輸入的鍵', () => {
    render(<ProviderKeysTab />);
    const pwds = document.querySelectorAll('input[type="password"]');
    // 第一個是 anthropic（PROVIDER_KEYS 順序）
    fireEvent.change(pwds[0], { target: { value: 'sk-new-anthropic' } });
    fireEvent.click(screen.getByRole('button', { name: /儲存金鑰/ }));
    expect(mockSaveKeys).toHaveBeenCalledWith({ ANTHROPIC_API_KEY: 'sk-new-anthropic' });
  });

  it('儲存失敗時顯示錯誤訊息（不再靜默）', async () => {
    mockSaveKeys.mockResolvedValueOnce(false);
    render(<ProviderKeysTab />);
    const pwds = document.querySelectorAll('input[type="password"]');
    fireEvent.change(pwds[0], { target: { value: 'sk-bad' } });
    fireEvent.click(screen.getByRole('button', { name: /儲存金鑰/ }));
    expect(await screen.findByText(errorMsg('CONFIG_SAVE_FAILED'))).toBeDefined();
  });

  it('值被擋下時說出規則，不只說儲存失敗', async () => {
    mockSaveKeys.mockResolvedValueOnce('rejected');
    render(<ProviderKeysTab />);
    fireEvent.change(document.querySelectorAll('input[type="password"]')[0], { target: { value: 'sk-a$b' } });
    fireEvent.click(screen.getByRole('button', { name: /儲存金鑰/ }));
    expect(await screen.findByText('值不能有 $、空白後面的 #、換行，不能用引號或「# 」開頭，'
      + '前後也不能有全形空白之類的特殊空白，所以沒有存檔。')).toBeDefined();
    expect(screen.queryByText('已儲存')).toBeNull();
  });

  it('換了去處要重填金鑰：照 hook 給的原因說', async () => {
    mockSaveKeys.mockResolvedValueOnce('「OPENAI_API_KEY」的網址和原本的不同');
    render(<ProviderKeysTab />);
    const openai = document.querySelectorAll('input[type="password"]')[1];
    fireEvent.change(openai, { target: { value: 'made-up' } });
    fireEvent.click(screen.getByRole('button', { name: /儲存金鑰/ }));
    expect(await screen.findByText('「OPENAI_API_KEY」的網址和原本的不同')).toBeInTheDocument();
    expect(screen.queryByText('已儲存')).toBeNull();
  });

  it.each([
    ['valid', '✓ 金鑰有效，已更新可用模型'],
    ['invalid:401', '✗ 金鑰無效（401）'],
    ['cleared', '已清除。重建容器後才算真的清掉，只重開會再回來'],
    ['pending_restart', '已存檔，但還沒開始用：設定檔裡這一家的網址和現在用的不同。'
      + '用 Docker 的話要重建容器（docker compose up -d；'
      + 'GHCR 安裝要加 -f docker-compose.ghcr.yml），只重新啟動不夠；'
      + '直接在電腦上跑的，重新啟動 Touka 就好。'
      + '網址不是寫在 .env 的話，請把同一個網址也寫進 .env。'],
    ['unverified', '已存檔。這個網址沒有模型清單可以查，或現在查不到，沒辦法在這裡確認金鑰；'
      + '開一個對話試試看就知道。'],
    // 後端比畫面新：不認得的結果不能說成「已清除」
    ['something_new', '已存檔'],
  ])('試用結果 %s：說對的那一句', (verdict, expected) => {
    mockHook.lastProbe = { OPENAI_API_KEY: verdict };
    render(<ProviderKeysTab />);
    const line = screen.getByText('OpenAI', { selector: 'span' }).parentElement!;
    expect(line.textContent).toBe(`OpenAI: ${expected}`);
    // 只有真的無效才用錯誤的顏色
    expect(line.className.includes('text-destructive')).toBe(verdict.startsWith('invalid:'));
  });

  it('頁面說明：通常馬上生效，網址也改過時要重建容器', () => {
    render(<ProviderKeysTab />);
    expect(screen.getByText('金鑰通常馬上生效，存檔後會自動試一次並回報；'
      + '設定檔裡的網址也改過時，要重建容器才生效。')).toBeInTheDocument();
  });

  it('英文也說得出這三種結果，網址改過時不再說「不用重開」', async () => {
    const en = (await import('@/locales/en/translation.json')).default.settings.provider_keys_tab;
    expect(en.probe_pending_restart).toContain('not in use yet');
    expect(en.probe_pending_restart).toContain('docker compose up -d');
    expect(en.probe_unverified).toContain("can't be confirmed here");
    expect(en.probe_saved).toBe('Saved');
    expect(en.restart_notice).not.toContain('no restart');
    expect(en.restart_notice).toContain('recreate the container');
  });

  it('已設定的金鑰才顯示「清除」鈕，點擊（確認後）呼叫 clearKey', () => {
    render(<ProviderKeysTab />);
    // 只有 ANTHROPIC_API_KEY 為 true → 恰好一個清除鈕
    const clearBtns = screen.getAllByRole('button', { name: '清除' });
    expect(clearBtns).toHaveLength(1);
    fireEvent.click(clearBtns[0]);
    expect(mockClearKey).toHaveBeenCalledWith('ANTHROPIC_API_KEY');
  });
});
