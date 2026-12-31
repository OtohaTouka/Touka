import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, fireEvent, waitFor, act } from '@testing-library/react';
import React from 'react';
import i18n from '@/lib/i18n';

// fetchTouka mock：依路徑/方法分支，模擬後端回應。
vi.mock('@/lib/connections', () => ({
  getActiveProxyUrl: vi.fn(() => 'http://localhost:8000'),
  fetchTouka: vi.fn((_url: string, path: string, opts?: { method?: string; body?: string }) => {
    if (path === '/v1/system/backup/schedule') {
      if (opts?.method === 'POST') {
        const body = JSON.parse(opts.body as string);
        return Promise.resolve({ ok: true, json: () => Promise.resolve({ ...body, last_run_epoch: null }) });
      }
      return Promise.resolve({
        ok: true,
        json: () => Promise.resolve({
          enabled: false, frequency: 'daily', time_of_day: '03:00',
          weekday: 0, retention_count: 7, last_run_epoch: null,
        }),
      });
    }
    if (path === '/v1/system/backups') {
      return Promise.resolve({
        ok: true,
        json: () => Promise.resolve([
          { filename: 'backup_1.zip', size_mb: 1.2, created_at: '2026-06-22 10:00' },
        ]),
      });
    }
    if (path === '/v1/system/backups/stats') {
      return Promise.resolve({
        ok: true,
        json: () => Promise.resolve({
          count: 1, total_size_mb: 1.2, oldest: '2026-06-22 10:00',
          newest: '2026-06-22 10:00', free_disk_mb: 5000,
        }),
      });
    }
    if (path === '/v1/system/backup/run') {
      return Promise.resolve({ ok: false, status: 403 }); // F2: 非 ok 失敗
    }
    if (path === '/v1/system/restore/run') {
      return Promise.resolve({ ok: false, status: 404 }); // F3: 檔案不存在
    }
    if (path.endsWith('/download')) {
      return Promise.resolve({ ok: true, blob: () => Promise.resolve(new Blob(['enc-bytes'])) });
    }
    return Promise.resolve({ ok: true, json: () => Promise.resolve([]) }); // DELETE fallback
  }),
}));

vi.mock('sonner', () => ({
  toast: { error: vi.fn(), success: vi.fn(), warning: vi.fn() },
}));

// confirmToast 直接執行回呼，便於測「確認後刪除」流程（無需掛 Toaster）。
vi.mock('@/hooks/useConfirmToast', () => ({
  useConfirmToast: () => ({ confirmToast: (_m: string, cb: () => void) => cb() }),
}));

import { EnvSettings } from '../EnvSettings';
import { fetchTouka } from '@/lib/connections';
import { ERRORS } from '@/lib/error_codes';
import { toast } from 'sonner';

const t = (k: string, opts?: Record<string, unknown>) => i18n.t(k, opts);

describe('EnvSettings P1-D 回饋', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('F2：建立備份非 ok（403）時跳錯誤 toast（不再靜默）', async () => {
    render(<EnvSettings />);
    const btn = await screen.findByText(t('dashboard.env_settings.create_backup_now'));
    fireEvent.click(btn);
    await waitFor(() => expect(toast.error).toHaveBeenCalled());
  });

  it.each([[false, 1], [true, 0], [undefined, 0]])(
    '備份有沒有帶到心跳排程（%s）：沒帶到才提醒，而且要他自己關掉', async (schedules_included, times) => {
      const mocked = vi.mocked(fetchTouka);
      const base = mocked.getMockImplementation()!;
      mocked.mockImplementation((url, path, opts) => path === '/v1/system/backup/run'
        ? Promise.resolve(Response.json({ status: 'success', schedules_included }))
        : base(url, path, opts));
      try {
        render(<EnvSettings />);
        fireEvent.click(await screen.findByText(t('dashboard.env_settings.create_backup_now')));
        await screen.findByText(t('dashboard.env_settings.backup_success'));
        await waitFor(() => expect(mocked.mock.calls.filter(([, p]) => p === '/v1/system/backups')).toHaveLength(2));
        expect(toast.warning).toHaveBeenCalledTimes(times);
        if (times) {
          expect(toast.warning).toHaveBeenCalledWith(
            t('dashboard.env_settings.backup_no_schedules'), expect.objectContaining({ duration: Infinity, closeButton: true }),
          );
        }
        expect(toast.error).not.toHaveBeenCalled();
      } finally {
        mocked.mockImplementation(base);
      }
    },
  );

  it('F3：還原失敗（404）時跳錯誤 toast（依錯誤碼分流，非一律權限）', async () => {
    render(<EnvSettings />);
    const restoreBtn = await screen.findByText(t('dashboard.env_settings.restore_this_version'));
    fireEvent.click(restoreBtn);
    // P1a：須先輸入密碼，確認鈕才啟用
    fireEvent.change(
      screen.getByPlaceholderText(t('dashboard.env_settings.confirm_restore_password_placeholder')),
      { target: { value: 'mypassword' } },
    );
    const confirmBtn = await screen.findByText(t('dashboard.env_settings.confirm_restore_action'));
    fireEvent.click(confirmBtn);
    await waitFor(() => expect(toast.error).toHaveBeenCalled());
  });

  it('還原時密碼打錯（403 AUTH_REAUTH_FAILED）：顯示密碼二次驗證失敗，只送一次', async () => {
    const mocked = vi.mocked(fetchTouka);
    const base = mocked.getMockImplementation()!;
    mocked.mockImplementation((url, path, opts) => path === '/v1/system/restore/run'
      ? Promise.resolve(Response.json(
        { detail: { code: 'AUTH_REAUTH_FAILED', id: ERRORS.AUTH_REAUTH_FAILED.id } }, { status: 403 },
      ))
      : base(url, path, opts));
    try {
      render(<EnvSettings />);
      fireEvent.click(await screen.findByText(t('dashboard.env_settings.restore_this_version')));
      fireEvent.change(
        screen.getByPlaceholderText(t('dashboard.env_settings.confirm_restore_password_placeholder')),
        { target: { value: 'WRONG' } },
      );
      fireEvent.click(await screen.findByText(t('dashboard.env_settings.confirm_restore_action')));
      await waitFor(() => expect(toast.error).toHaveBeenCalledWith(t('error.auth.reauth_failed')));
      expect(mocked.mock.calls.filter(([, p]) => p === '/v1/system/restore/run')).toHaveLength(1);
    } finally {
      mocked.mockImplementation(base);
    }
  });

  it('I3: 還原確認框以 <Trans> 帶入檔名（不再硬寫拼接）', async () => {
    render(<EnvSettings />);
    const restoreBtn = await screen.findByText(t('dashboard.env_settings.restore_this_version'));
    fireEvent.click(restoreBtn);
    expect(await screen.findByText(/backup_1\.zip/, { selector: 'span' })).toBeTruthy();
  });

  it('A4: 重新整理鈕有 aria-label', async () => {
    render(<EnvSettings />);
    expect(await screen.findByLabelText(t('dashboard.env_settings.refresh_backups_aria'))).toBeTruthy();
  });

  it('mount 時抓取備份清單（GET /v1/system/backups）', async () => {
    render(<EnvSettings />);
    await waitFor(() =>
      expect(fetchTouka).toHaveBeenCalledWith('http://localhost:8000', '/v1/system/backups'),
    );
  });
});

describe('EnvSettings 軌1 Phase 1', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('P1a: 還原確認鈕在未輸入密碼前停用、輸入後啟用', async () => {
    render(<EnvSettings />);
    fireEvent.click(await screen.findByText(t('dashboard.env_settings.restore_this_version')));
    const confirmBtn = (await screen.findByText(t('dashboard.env_settings.confirm_restore_action'))).closest('button')!;
    expect(confirmBtn.disabled).toBe(true);
    fireEvent.change(
      screen.getByPlaceholderText(t('dashboard.env_settings.confirm_restore_password_placeholder')),
      { target: { value: 'pw' } },
    );
    expect(confirmBtn.disabled).toBe(false);
  });

  it('P1a: 還原請求帶 current_password', async () => {
    render(<EnvSettings />);
    fireEvent.click(await screen.findByText(t('dashboard.env_settings.restore_this_version')));
    fireEvent.change(
      screen.getByPlaceholderText(t('dashboard.env_settings.confirm_restore_password_placeholder')),
      { target: { value: 'secret-pw' } },
    );
    fireEvent.click(await screen.findByText(t('dashboard.env_settings.confirm_restore_action')));
    await waitFor(() => {
      const call = vi.mocked(fetchTouka).mock.calls.find(c => c[1] === '/v1/system/restore/run');
      expect(call).toBeTruthy();
      expect(JSON.parse((call![2] as { body: string }).body).current_password).toBe('secret-pw');
    });
  });

  it('P1b: 刪除備份 → 確認後打 DELETE 並刷新', async () => {
    render(<EnvSettings />);
    const delBtn = await screen.findByLabelText(
      t('dashboard.env_settings.delete_backup_aria', { filename: 'backup_1.zip' }),
    );
    fireEvent.click(delBtn);
    await waitFor(() => {
      const call = vi.mocked(fetchTouka).mock.calls.find(c => c[1] === '/v1/system/backups/backup_1.zip');
      expect(call).toBeTruthy();
      expect((call![2] as { method: string }).method).toBe('DELETE');
    });
    await waitFor(() => expect(toast.success).toHaveBeenCalled());
  });

  it('P1c: 顯示備份統計列（數量）', async () => {
    render(<EnvSettings />);
    expect(await screen.findByText(t('dashboard.env_settings.stats_backups', { count: 1 }))).toBeTruthy();
  });
});

describe('EnvSettings 軌1 Phase 2 — 加密下載（ADR-0108）', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    // jsdom 無 URL.createObjectURL / blob anchor 下載 → 樁住。
    URL.createObjectURL = vi.fn(() => 'blob:mock');
    URL.revokeObjectURL = vi.fn();
  });

  /** 打開下載視窗，回傳兩個欄位與下載鈕。 */
  async function openDownload() {
    render(<EnvSettings />);
    fireEvent.click(await screen.findByLabelText(
      t('dashboard.env_settings.download_backup_aria', { filename: 'backup_1.zip' }),
    ));
    return {
      passphrase: (await screen.findByLabelText(
        t('dashboard.env_settings.download_passphrase_label'))) as HTMLInputElement,
      login: screen.getByLabelText(
        t('dashboard.env_settings.download_password_label')) as HTMLInputElement,
      button: screen.getByText(t('dashboard.env_settings.download_action')).closest('button')!,
    };
  }

  const type = (input: HTMLInputElement, value: string) =>
    fireEvent.change(input, { target: { value } });

  const downloads = () => vi.mocked(fetchTouka).mock.calls
    .filter(c => c[1] === '/v1/system/backups/backup_1.zip/download');

  /** 下一次下載回什麼；其他請求照舊。 */
  function answerDownload(reply: () => Promise<Response>) {
    const base = vi.mocked(fetchTouka).getMockImplementation()!;
    vi.mocked(fetchTouka).mockImplementation((...args) =>
      args[1].endsWith('/download') ? reply() : base(...args));
    return () => { vi.mocked(fetchTouka).mockImplementation(base); };
  }

  it('P2: 密語滿 12 字、而且填了登入密碼，才能按下載', async () => {
    const { passphrase, login, button } = await openDownload();
    expect(button.disabled).toBe(true);
    type(login, 'my-login');
    type(passphrase, 'eleven-char');
    expect(button.disabled).toBe(true); // 11 字仍停用
    type(passphrase, 'long-enough-pass');
    expect(button.disabled).toBe(false);
    type(login, '');
    expect(button.disabled).toBe(true); // 沒填登入密碼
  });

  it('兩個密碼欄分開標：密語是新的，登入密碼是現在的', async () => {
    const { passphrase, login } = await openDownload();
    expect(passphrase.autocomplete).toBe('new-password');
    expect(login.autocomplete).toBe('current-password');
    expect(login.type).toBe('password');
  });

  it('核對密碼與加密時不能再按也不能關；開始傳就關，不等整個檔案傳完', async () => {
    let finish!: (res: Response) => void;
    const restore = answerDownload(() => new Promise<Response>(resolve => { finish = resolve; }));
    try {
      const { passphrase, login, button } = await openDownload();
      type(passphrase, 'long-enough-pass');
      type(login, 'my-login');
      fireEvent.click(button);
      await waitFor(() => expect(button.disabled).toBe(true));
      fireEvent.click(button);
      expect(downloads()).toHaveLength(1);
      const cancel = screen.getByText(t('dashboard.env_settings.cancel')).closest('button')!;
      expect(cancel.disabled).toBe(true);
      fireEvent.keyDown(passphrase, { key: 'Escape' });
      expect(screen.queryByText(t('dashboard.env_settings.download_title'))).toBeTruthy();

      let sendFile!: (file: Blob) => void;
      const slow = new Response();
      slow.blob = () => new Promise<Blob>(resolve => { sendFile = resolve; });
      await act(async () => { finish(slow); });
      await waitFor(() =>
        expect(screen.queryByText(t('dashboard.env_settings.download_title'))).toBeNull());
      expect(toast.success).not.toHaveBeenCalled();

      // 檔案還在傳的時候可以再打開，剛打的字不會被前一次清掉
      fireEvent.click(screen.getByLabelText(
        t('dashboard.env_settings.download_backup_aria', { filename: 'backup_1.zip' }),
      ));
      const again = (await screen.findByLabelText(
        t('dashboard.env_settings.download_password_label'))) as HTMLInputElement;
      type(again, 'my-login');
      await act(async () => { sendFile(new Blob(['enc-bytes'])); });
      await waitFor(() => expect(toast.success).toHaveBeenCalled());
      expect(again.value).toBe('my-login');
    } finally {
      restore();
    }
  });

  it('密碼打錯：視窗還在、登入密碼清掉、密語還在', async () => {
    const reauth = { detail: { code: 'AUTH_REAUTH_FAILED', id: ERRORS.AUTH_REAUTH_FAILED.id } };
    const restore = answerDownload(() => Promise.resolve(Response.json(reauth, { status: 403 })));
    try {
      const { passphrase, login, button } = await openDownload();
      type(passphrase, 'long-enough-pass');
      type(login, 'WRONG');
      fireEvent.click(button);
      await waitFor(() =>
        expect(toast.error).toHaveBeenCalledWith(t(ERRORS.AUTH_REAUTH_FAILED.i18n)));
      await waitFor(() => expect(login.value).toBe(''));
      expect(passphrase.value).toBe('long-enough-pass');
      expect(button.disabled).toBe(true); // 要重打才能再試
      expect(toast.success).not.toHaveBeenCalled();
      expect(URL.createObjectURL).not.toHaveBeenCalled();
      type(login, 'my-login');
      expect(button.disabled).toBe(false);
    } finally {
      restore();
    }
  });

  it('連不上：一樣留著視窗，只清登入密碼', async () => {
    const restore = answerDownload(() => Promise.reject(new TypeError('offline')));
    try {
      const { passphrase, login, button } = await openDownload();
      type(passphrase, 'long-enough-pass');
      type(login, 'my-login');
      fireEvent.click(button);
      await waitFor(() => expect(toast.error).toHaveBeenCalled());
      await waitFor(() => expect(login.value).toBe(''));
      expect(passphrase.value).toBe('long-enough-pass');
    } finally {
      restore();
    }
  });

  it('畫面很矮（手機橫放）時視窗裡可以捲動，按得到最下面的按鈕', async () => {
    await openDownload();
    expect(screen.getByRole('dialog').className).toContain('max-h-[85vh] overflow-y-auto');
  });

  it('關掉再打開：兩個欄位都是空的', async () => {
    const { passphrase, login } = await openDownload();
    type(passphrase, 'long-enough-pass');
    type(login, 'my-login');
    fireEvent.click(screen.getByText(t('dashboard.env_settings.cancel')));
    fireEvent.click(await screen.findByLabelText(
      t('dashboard.env_settings.download_backup_aria', { filename: 'backup_1.zip' }),
    ));
    const again = [
      await screen.findByLabelText(t('dashboard.env_settings.download_passphrase_label')),
      screen.getByLabelText(t('dashboard.env_settings.download_password_label')),
    ] as HTMLInputElement[];
    expect(again.map(input => input.value)).toEqual(['', '']);
  });

  it('P2: 確認後 POST 帶 passphrase 與登入密碼，並觸發 blob 下載', async () => {
    const { passphrase, login, button } = await openDownload();
    type(passphrase, 'long-enough-pass');
    type(login, 'my-login');
    fireEvent.click(button);
    await waitFor(() => expect(downloads()).toHaveLength(1));
    expect(JSON.parse((downloads()[0][2] as { body: string }).body)).toEqual({
      passphrase: 'long-enough-pass', current_password: 'my-login',
    });
    await waitFor(() => expect(URL.createObjectURL).toHaveBeenCalled());
    await waitFor(() => expect(toast.success).toHaveBeenCalled());
  });
});

describe('EnvSettings 軌1 Phase 3 — 自動備份排程（ADR-0109）', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('P3: 顯示排程面板（啟用勾選框）', async () => {
    render(<EnvSettings />);
    expect(await screen.findByLabelText(t('dashboard.env_settings.schedule_enable'))).toBeTruthy();
  });

  it('P3: 勾選啟用後儲存 → POST 帶 enabled=true', async () => {
    render(<EnvSettings />);
    const chk = await screen.findByLabelText(t('dashboard.env_settings.schedule_enable'));
    fireEvent.click(chk);
    fireEvent.click(screen.getByText(t('dashboard.env_settings.schedule_save')));
    await waitFor(() => {
      const call = vi.mocked(fetchTouka).mock.calls.find(
        c => c[1] === '/v1/system/backup/schedule' && c[2]?.method === 'POST',
      );
      expect(call).toBeTruthy();
      expect(JSON.parse(call![2]!.body as string).enabled).toBe(true);
    });
    await waitFor(() => expect(toast.success).toHaveBeenCalled());
  });
});

describe('EnvSettings H1 — 還原後重整前先查狀態', () => {
  const baseFetch = vi.mocked(fetchTouka).getMockImplementation()!;
  const realLocation = window.location;
  let reload: ReturnType<typeof vi.fn>;

  // 依序回應每次狀態查詢；'down' 模擬伺服器重啟中連不上。
  const statusSequence = (...outcomes: Array<'idle' | 'running' | 'failed' | 'down'>) => {
    vi.mocked(fetchTouka).mockImplementation((url: string, path: string, opts?: RequestInit) => {
      if (path === '/v1/system/restore/run') {
        return Promise.resolve({ ok: true, json: () => Promise.resolve({ status: 'accepted' }) } as Response);
      }
      if (path === '/v1/system/restore/status') {
        const next = outcomes.shift() ?? 'idle';
        if (next === 'down') return Promise.reject(new TypeError('Failed to fetch'));
        const error_code = next === 'failed' ? 'SYSTEM_BACKUP_FAILED' : null;
        return Promise.resolve({ ok: true, json: () => Promise.resolve({ state: next, error_code }) } as Response);
      }
      return baseFetch(url, path, opts);
    });
  };

  const startRestore = async () => {
    render(<EnvSettings />);
    fireEvent.click(await screen.findByText(t('dashboard.env_settings.restore_this_version')));
    fireEvent.change(
      screen.getByPlaceholderText(t('dashboard.env_settings.confirm_restore_password_placeholder')),
      { target: { value: 'pw' } },
    );
    const confirm = await screen.findByText(t('dashboard.env_settings.confirm_restore_action'));
    vi.useFakeTimers();
    fireEvent.click(confirm);
  };
  const advance = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
  const statusCalls = () => vi.mocked(fetchTouka).mock.calls.filter(c => c[1] === '/v1/system/restore/status');

  beforeEach(() => {
    vi.clearAllMocks();
    reload = vi.fn();
    Object.defineProperty(window, 'location', { value: { ...realLocation, reload }, writable: true, configurable: true });
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.mocked(fetchTouka).mockImplementation(baseFetch);
    Object.defineProperty(window, 'location', { value: realLocation, writable: true, configurable: true });
  });

  it('還原失敗：跳錯誤、不自動重整、回到備份清單', async () => {
    statusSequence('failed');
    await startRestore();
    await advance(15_000);
    await advance(60_000);
    expect(toast.error).toHaveBeenCalledWith(t('dashboard.env_settings.restore_failed'), expect.anything());
    expect(reload).not.toHaveBeenCalled();
    expect(statusCalls()).toHaveLength(1);
    expect(screen.getByText(t('dashboard.env_settings.restore_this_version'))).toBeTruthy();
  });

  it('還原還在跑：先不重整、5 秒後再查，伺服器重啟後才重整', async () => {
    statusSequence('running', 'down');
    await startRestore();
    await advance(15_000);
    expect(reload).not.toHaveBeenCalled();
    await advance(5_000);
    expect(statusCalls()).toHaveLength(2);
    expect(reload).toHaveBeenCalledTimes(1);
  });

  it.each(['idle', 'down'] as const)('成功後重啟或查不到（%s）：照舊重整、不跳錯誤', async (outcome) => {
    statusSequence(outcome);
    await startRestore();
    await advance(14_000);
    expect(statusCalls()).toHaveLength(0);
    await advance(1_000);
    expect(reload).toHaveBeenCalledTimes(1);
    expect(toast.error).not.toHaveBeenCalled();
  });
});
