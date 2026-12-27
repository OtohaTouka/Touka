/**
 * AddConnectionForm 編輯模式 —— 安全回歸測試（#3）。
 *
 * 資安要求：編輯既有連線時，**既有 API Key 絕不可回填到表單／出現在 DOM**。未勾「更換金鑰」
 * 時連金鑰輸入框都不渲染（保留現有），只有明確勾選才出現新金鑰輸入框。
 */
import { describe, it, expect, vi } from 'vitest';
import { act, render, screen, fireEvent } from '@testing-library/react';
import React from 'react';
import { AddConnectionForm } from '../AddConnectionForm';
import type { ConnectionDraft } from '@/lib/connectionEdit';
import type { Connection } from '@/lib/types';

const SECRET = 'sk-super-secret-value';
const conn: Connection = {
  id: 'conn-x',
  name: 'My OpenAI',
  url: 'https://api.openai.com/v1',
  apiKey: SECRET,
  provider: 'openai',
  protocol: 'openai',
  enabled: true,
};

describe('AddConnectionForm 編輯模式（永不回填金鑰）', () => {
  it('既有金鑰不出現在任何輸入框，也不出現在畫面文字', () => {
    render(
      <AddConnectionForm onAdd={vi.fn()} editing={conn} onSave={vi.fn()} onCancelEdit={vi.fn()} />,
    );
    for (const el of Array.from(document.querySelectorAll('input'))) {
      expect((el as HTMLInputElement).value).not.toBe(SECRET);
    }
    expect(document.body.textContent ?? '').not.toContain(SECRET);
  });

  it('預設不渲染金鑰輸入框（保留現有），但帶入其餘欄位', () => {
    render(
      <AddConnectionForm onAdd={vi.fn()} editing={conn} onSave={vi.fn()} onCancelEdit={vi.fn()} />,
    );
    // 未勾「更換金鑰」→ 無 password 輸入框
    expect(document.querySelectorAll('input[type="password"]').length).toBe(0);
    // 非金鑰欄位有預填
    expect(screen.getByDisplayValue('My OpenAI')).toBeTruthy();
    expect(screen.getByDisplayValue('https://api.openai.com/v1')).toBeTruthy();
  });

  it('新增模式（無 editing）照常顯示金鑰輸入框', () => {
    render(<AddConnectionForm onAdd={vi.fn()} />);
    expect(document.querySelectorAll('input[type="password"]').length).toBe(1);
  });

  it('URL 欄位 placeholder 為所選供應商的預設 base_url（provider 感知，P4）', () => {
    render(<AddConnectionForm onAdd={vi.fn()} />);
    // 預設供應商 proxy → placeholder = PROVIDER_CATALOG.proxy.defaultBaseUrl
    expect(screen.getByPlaceholderText('http://localhost:8000')).toBeTruthy();
  });
});

describe('AddConnectionForm 換網址要重填金鑰（ADR-0361 決定 14 修訂）', () => {
  const NEEDED = '網址換了，原本的金鑰不會跟過去。請填新網址要用的金鑰；不需要金鑰就留空。';
  const KEPT = '保留現有金鑰（勾選上方以更換）';
  const keyInput = () => document.querySelector<HTMLInputElement>('input[type="password"]');
  const setUrl = (value: string) =>
    fireEvent.change(screen.getAllByRole('textbox')[1], { target: { value } });
  const save = () => fireEvent.click(screen.getByRole('button', { name: '儲存變更' }));

  const SWITCHES = '存檔會換後端並登出（會先問你）。金鑰不會跟過去，用得到的話，換過去之後再填；其他改動也請再看一次。';
  const pickProvider = (name: RegExp) => {
    Element.prototype.scrollIntoView = vi.fn();
    fireEvent.keyDown(screen.getAllByRole('combobox')[0], { key: 'Enter' });
    fireEvent.keyDown(screen.getByRole('option', { name }), { key: 'Enter' });
  };

  function edit(
    editing: Connection,
    onSave = vi.fn(async (..._args: unknown[]) => {}),
    switchesBackend?: (draft: ConnectionDraft) => boolean,
  ) {
    const props = { onAdd: vi.fn(), onCancelEdit: vi.fn(), editing, onSave, switchesBackend };
    render(<AddConnectionForm {...props} />);
    return onSave;
  }

  it('換了去處：金鑰欄自己打開並說明；改回來就收起', () => {
    edit(conn);
    expect(keyInput()).toBeNull();

    setUrl('https://other.test/v1');
    expect(keyInput()).not.toBeNull();
    expect(screen.getByText(NEEDED)).toBeTruthy();
    expect(screen.queryByText(KEPT)).toBeNull();
    // 換了網址就一定不沿用，不能取消勾選
    expect(screen.getByRole('checkbox')).toBeChecked();
    expect(screen.getByRole('checkbox')).toBeDisabled();

    setUrl(conn.url);
    expect(keyInput()).toBeNull();
    expect(screen.queryByText(NEEDED)).toBeNull();
    expect(screen.getByText(KEPT)).toBeTruthy();
    expect(screen.getByRole('checkbox')).not.toBeChecked();
    expect(screen.getByRole('checkbox')).toBeEnabled();
  });

  it('Touka Proxy 那一種：說明留空就不會改；換成別的供應商就照一般的說明', () => {
    edit({ ...conn, provider: 'proxy', url: 'http://localhost:8000' });
    setUrl('http://office.lan:8000');
    const note = '金鑰留空的話，存著的網址和金鑰都不會變。要換網址，請把金鑰一起重填，或刪掉這一筆再新增。';
    expect(screen.getByText(note)).toBeTruthy();
    expect(screen.queryByText(NEEDED)).toBeNull();
    pickProvider(/LiteLLM/);
    expect(screen.getByText(NEEDED)).toBeTruthy();
    expect(screen.queryByText(note)).toBeNull();
  });

  it('別的供應商改成 Touka Proxy 又換網址：照一般的說明（後端看的是存著的那一筆）', () => {
    edit(conn);
    pickProvider(/Touka/);
    setUrl('http://office.lan:8000');
    expect(screen.getByText(NEEDED)).toBeTruthy();
    expect(screen.queryByText(/存著的網址和金鑰都不會變/)).toBeNull();
  });

  it('存檔會換後端：只說換後端，用的是表單現在的內容', () => {
    const switchesBackend = vi.fn(({ url, provider }: ConnectionDraft) =>
      provider !== 'proxy' || url === 'http://office.lan:8000');
    edit({ ...conn, provider: 'proxy', url: 'http://home.lan:8000' }, undefined, switchesBackend);
    expect(screen.queryByText(SWITCHES)).toBeNull();

    setUrl('http://office.lan:8000');
    expect(screen.getByText(SWITCHES)).toBeTruthy();
    expect(screen.queryByText(/存著的網址和金鑰都不會變/)).toBeNull();

    setUrl('http://home.lan:8000');
    expect(screen.queryByText(SWITCHES)).toBeNull();

    pickProvider(/LiteLLM/); // 網址沒變，這一筆不再是 Proxy
    expect(screen.getByText(SWITCHES)).toBeTruthy();
    expect(screen.queryByText(NEEDED)).toBeNull();
  });

  it('存檔會換後端、原本沒有存金鑰：一樣要說，勾了更換金鑰也還在', () => {
    edit({ ...conn, apiKey: '', provider: 'proxy' }, undefined, ({ url }) => url !== conn.url);
    setUrl('http://office.lan:8000');
    expect(screen.getByText(SWITCHES)).toBeTruthy();
    fireEvent.click(screen.getByRole('checkbox', { name: '更換 API Key' }));
    fireEvent.change(keyInput()!, { target: { value: 'made-up-key' } });
    expect(screen.getByText(SWITCHES)).toBeTruthy();
  });

  it('只差結尾斜線、大小寫、預設埠：不打開', () => {
    edit(conn);
    for (const tail of ['api.openai.com/v1/', 'API.OpenAI.com/v1', 'api.openai.com:443/v1']) {
      setUrl(`https://${tail}`);
      expect(keyInput()).toBeNull();
      expect(screen.queryByText(NEEDED)).toBeNull();
    }
  });

  it('原本就沒有金鑰：換網址不打開', () => {
    edit({ ...conn, apiKey: '' });
    setUrl('https://other.test/v1');
    expect(keyInput()).toBeNull();
    expect(screen.queryByText(NEEDED)).toBeNull();
  });

  it.each(['new-key', ''])('換了網址送出（金鑰欄「%s」）：一律當成更換金鑰', async (typed) => {
    const onSave = edit(conn);
    setUrl('https://other.test/v1');
    if (typed) fireEvent.change(keyInput()!, { target: { value: typed } });
    await act(async () => { save(); });
    expect(onSave).toHaveBeenCalledWith(
      'conn-x', expect.objectContaining({ url: 'https://other.test/v1', apiKey: typed }), true);
  });

  it('打了金鑰又把網址改回來：送出時保留原本的金鑰', async () => {
    const onSave = edit(conn);
    setUrl('https://other.test/v1');
    fireEvent.change(keyInput()!, { target: { value: 'typed-then-gone' } });
    setUrl(conn.url);
    await act(async () => { save(); });
    expect(onSave).toHaveBeenCalledWith('conn-x', expect.anything(), false);
  });

  it('等結果的時候按鈕不能按；有結果後可以再按', async () => {
    let finish: () => void = () => {};
    const onSave = edit(conn, vi.fn(() => new Promise<void>(resolve => { finish = resolve; })));
    save();
    expect(screen.getByRole('button', { name: '儲存變更' })).toBeDisabled();
    expect(screen.getByRole('button', { name: '取消' })).toBeDisabled();
    save();
    expect(onSave).toHaveBeenCalledTimes(1);

    await act(async () => { finish(); });
    expect(screen.getByRole('button', { name: '儲存變更' })).toBeEnabled();
    expect(screen.getByRole('button', { name: '取消' })).toBeEnabled();
  });
});

it('新增：填的每一欄都送出去，金鑰也在', () => {
  const onAdd = vi.fn();
  render(<AddConnectionForm onAdd={onAdd} />);
  const [name, url] = screen.getAllByRole('textbox');
  fireEvent.change(name, { target: { value: 'Office' } });
  fireEvent.change(url, { target: { value: 'http://office.lan:8000' } });
  fireEvent.change(document.querySelector('input[type="password"]')!, { target: { value: 'typed-key' } });
  fireEvent.click(screen.getByRole('button', { name: /新增連線/ }));

  expect(onAdd.mock.calls).toEqual([[{
    name: 'Office', url: 'http://office.lan:8000', apiKey: 'typed-key',
    provider: 'proxy', protocol: 'openai', enabled: true, requestTimeoutMs: undefined,
  }]]);
});

describe('AddConnectionForm 逾時欄位（P5-#4）', () => {
  it('填逾時秒數 → onAdd 帶 requestTimeoutMs（秒×1000）', () => {
    const onAdd = vi.fn();
    render(<AddConnectionForm onAdd={onAdd} />);
    fireEvent.change(screen.getByPlaceholderText('http://localhost:8000'), { target: { value: 'http://x' } });
    fireEvent.change(screen.getByPlaceholderText('留空＝不限'), { target: { value: '30' } });
    fireEvent.click(screen.getByRole('button', { name: /新增連線/ }));
    expect(onAdd).toHaveBeenCalledTimes(1);
    expect(onAdd.mock.calls[0][0].requestTimeoutMs).toBe(30000);
  });

  it('逾時留空 → onAdd 帶 requestTimeoutMs undefined（不限）', () => {
    const onAdd = vi.fn();
    render(<AddConnectionForm onAdd={onAdd} />);
    fireEvent.change(screen.getByPlaceholderText('http://localhost:8000'), { target: { value: 'http://x' } });
    fireEvent.click(screen.getByRole('button', { name: /新增連線/ }));
    expect(onAdd).toHaveBeenCalledTimes(1);
    expect(onAdd.mock.calls[0][0].requestTimeoutMs).toBeUndefined();
  });
});

describe('AddConnectionForm 直連標示（P10）', () => {
  const NOTICE = '直連：從瀏覽器直接打模型，沒有工具、不受權限模式管、不記帳。';

  it('非 Touka Proxy 的連線標明直連沒有工具、不受權限模式管、不記帳', () => {
    render(<AddConnectionForm onAdd={vi.fn()} editing={conn} onSave={vi.fn()} onCancelEdit={vi.fn()} />);
    expect(screen.getByRole('note')).toHaveTextContent(NOTICE);
  });

  it('Touka Proxy 連線不顯示直連標示', () => {
    render(<AddConnectionForm onAdd={vi.fn()} />);
    expect(screen.queryByText(NOTICE)).toBeNull();
  });
});
