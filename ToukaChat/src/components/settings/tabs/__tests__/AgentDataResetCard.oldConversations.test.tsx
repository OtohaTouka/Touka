import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import i18n from '@/lib/i18n';
import type { fetchTouka } from '@/lib/connections';
import type { AgentResetResponse, LastResetStatus } from '@/lib/types';
import { toast } from 'sonner';
import { ERRORS } from '@/lib/error_codes';
import zhTW from '@/locales/zh-TW/translation.json';
import en from '@/locales/en/translation.json';

const RESET_PATH = '/v1/admin/agents/jin-soul/reset';
const SESSIONS = { name: 'sessions', purged: 2, remaining: 0, error: '' };
const CLEARED = { name: 'legacy', purged: 1, remaining: 0, error: '' };
/** 有這個勾以前就在送的欄位. */
const BEFORE = ['confirm', 'confirm_agent_id', 'current_password', 'scrub_backups', 'scrub_acknowledged'];
const KEPT = [{ name: 'legacy', reason: '...' }, { name: 'project_audit', reason: '...' }];

let resetReply: () => Promise<Response>;
let last: Partial<LastResetStatus>;

const mockFetch = vi.fn((...[_u, path]: Parameters<typeof fetchTouka>) => {
    if (path === '/v1/models') {
        return Promise.resolve(Response.json({ data: [{ id: 'jin-soul', name: 'Jin', is_agent: true }] }));
    }
    if (path === '/v1/admin/agents/reset/last') return Promise.resolve(Response.json(last));
    if (path === RESET_PATH) return resetReply();
    return Promise.resolve(new Response(null, { status: 404 }));
});

vi.mock('@/lib/connections', () => ({
    getActiveProxyUrl: vi.fn(() => 'http://localhost:8000'),
    fetchTouka: (...args: Parameters<typeof fetchTouka>) => mockFetch(...args),
}));
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

import { AgentDataResetCard } from '../AgentDataResetCard';

const text = (key: string) => i18n.t(`settings.agent_reset.old_conversations.${key}`);

/** 伺服器的報告：沒勾時舊對話庫列在保留，勾了就列在清除結果裡. */
function report(overrides: Partial<AgentResetResponse> = {}): AgentResetResponse {
    return {
        agent_id: 'jin-soul', clean: true, backup: { status: 'success', message: 'ok', filename: 'Touka_Backup_r.zip' },
        stores: [SESSIONS], retained: KEPT, scrub: null, ...overrides,
    };
}

const withFolder = (folder: typeof CLEARED, clean = true) => report({ clean, stores: [folder, SESSIONS], retained: KEPT.slice(1) });

function replyWith(body: AgentResetResponse): void {
    resetReply = () => Promise.resolve(Response.json(body));
}

async function openDialog() {
    render(<AgentDataResetCard />);
    fireEvent.click(await screen.findByRole('button', { name: /重置資料/ }));
    return within(await screen.findByRole('dialog'));
}

const option = () => screen.getByRole('checkbox', { name: text('option_label') });
const scrubOption = () => screen.getByRole('checkbox', { name: i18n.t('settings.agent_reset.scrub.option_label') });

function submit() {
    fireEvent.change(screen.getByPlaceholderText('jin-soul'), { target: { value: 'jin-soul' } });
    fireEvent.change(screen.getByPlaceholderText(/你的帳號密碼/), { target: { value: 'pw' } });
    fireEvent.click(screen.getByRole('button', { name: /確認重置/ }));
}

async function sent(): Promise<Record<string, unknown>> {
    const call = await waitFor(() => {
        const found = mockFetch.mock.calls.find((c) => c[1] === RESET_PATH);
        if (typeof found?.[2]?.body !== 'string') throw new Error('no reset request yet');
        return found[2].body;
    });
    return JSON.parse(call);
}

describe('AgentDataResetCard：連舊對話也清掉（ADR-0390）', () => {
    beforeEach(() => {
        vi.clearAllMocks();
        last = { state: 'idle' };
        replyWith(report());
    });

    it('預設不勾：說舊對話會留著、靈魂還查得到，送出的和以前一樣（沒有這個欄位），結果說沒有清', async () => {
        const dialog = await openDialog();
        expect(option().getAttribute('aria-checked')).toBe('false');
        expect(dialog.getByText(text('keep_line'))).toBeDefined();
        expect(dialog.queryByText(text('wipe_line'))).toBeNull();
        expect(dialog.queryByText(text('what'))).toBeNull();
        submit();
        expect(Object.keys(await sent())).toEqual(BEFORE);  // 舊的後端不認得新欄位，送了連沒勾的都會被拒絕
        expect(await dialog.findByText(text('kept'))).toBeDefined();
        expect(dialog.queryByText(text('cleared'))).toBeNull();
        expect(toast.success).toHaveBeenCalledTimes(1);
    });

    it('勾了：展開會刪掉什麼、別人的也會、備份裡還有；改列在將清除，送出 true', async () => {
        replyWith(withFolder(CLEARED));
        const dialog = await openDialog();
        fireEvent.click(option());
        for (const key of ['what', 'shared', 'backup', 'wipe_line']) expect(dialog.getByText(text(key))).toBeDefined();
        expect(dialog.queryByText(text('keep_line'))).toBeNull();
        submit();
        const body = await sent();
        expect(body.clear_old_conversations).toBe(true);
        expect(body.scrub_backups).toBe(false);
        expect(await dialog.findByText(text('cleared'))).toBeDefined();
        expect(dialog.queryByText(text('kept'))).toBeNull();
        expect(toast.success).toHaveBeenCalledTimes(1);
    });

    it('再按一下就取消；兩個勾互不影響', async () => {
        const dialog = await openDialog();
        fireEvent.click(option());
        fireEvent.click(scrubOption());
        expect(option().getAttribute('aria-checked')).toBe('true');
        fireEvent.click(option());
        expect(scrubOption().getAttribute('aria-checked')).toBe('true');
        expect(dialog.getByText(text('keep_line'))).toBeDefined();
        fireEvent.click(dialog.getByRole('button', { name: i18n.t('settings.agent_reset.scrub.acknowledge') }));
        submit();
        const body = await sent();
        expect(Object.keys(body)).toEqual(BEFORE);
        expect(body.scrub_backups).toBe(true);
    });

    it('關掉再開、或看過以前的結果再開，都要重新勾', async () => {
        last = { state: 'done', agent_id: 'jin-soul', finished_at: 1767225600, report: report() };
        await openDialog();
        fireEvent.click(option());
        fireEvent.click(screen.getByRole('button', { name: i18n.t('settings.agent_reset.cancel') }));
        await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
        fireEvent.click(screen.getByRole('button', { name: /重置資料/ }));
        await screen.findByRole('dialog');
        expect(option().getAttribute('aria-checked')).toBe('false');
    });

    it.each([
        ['刪不掉', { ...CLEARED, purged: 0, remaining: 1, error: 'purge_failed' }],
        ['清完又有搬進來的', { ...CLEARED, remaining: 1 }],
        ['沒辦法確認', { ...CLEARED, error: 'verify_failed' }],
    ])('沒清完（%s）：說可能還查得到、再做一次就接著清，不說清掉了', async (_name, folder) => {
        replyWith(withFolder(folder, false));
        const dialog = await openDialog();
        fireEvent.click(option());
        submit();
        expect(await dialog.findByText(text('unfinished'))).toBeDefined();
        expect(dialog.queryByText(text('cleared'))).toBeNull();
        expect(dialog.queryByText(text('kept'))).toBeNull();
        expect(toast.success).not.toHaveBeenCalled();
    });

    it('沒有東西要清：不說清掉了，也不說備份裡還有', async () => {
        replyWith(withFolder({ ...CLEARED, purged: 0 }));
        const dialog = await openDialog();
        fireEvent.click(option());
        submit();
        expect(await dialog.findByText(text('nothing'))).toBeDefined();
        for (const key of ['cleared', 'kept', 'unfinished']) expect(dialog.queryByText(text(key))).toBeNull();
        expect(toast.success).toHaveBeenCalledTimes(1);
    });

    it('後端比網頁舊、不認得這個勾：說它不收、什麼都沒有重置，不說結果不明；表單還在', async () => {
        const detail = [{ type: 'extra_forbidden', loc: ['body', 'clear_old_conversations'], msg: 'Extra inputs are not permitted', input: true }];
        resetReply = () => Promise.resolve(Response.json({ detail }, { status: 422 }));
        const dialog = await openDialog();
        fireEvent.click(option());
        submit();
        await waitFor(() => expect(toast.error).toHaveBeenCalledExactlyOnceWith(i18n.t('settings.agent_reset.not_accepted')));
        expect(dialog.queryByText(i18n.t('settings.agent_reset.result_unknown'))).toBeNull();
        expect(option().getAttribute('aria-checked')).toBe('true');
    });

    it.each([408, 413])('沒有錯誤碼的 %i 仍說結果不明：不能說什麼都沒有重置', async (status) => {
        resetReply = () => Promise.resolve(new Response('', { status }));
        const dialog = await openDialog();
        submit();
        expect(await dialog.findByText(i18n.t('settings.agent_reset.result_unknown'))).toBeDefined();
        expect(toast.error).not.toHaveBeenCalledWith(i18n.t('settings.agent_reset.not_accepted'));
    });

    it('有錯誤碼的 422 照錯誤碼說', async () => {
        const { id, i18n: key } = ERRORS.VALIDATION_ERROR;
        resetReply = () => Promise.resolve(Response.json({ detail: { code: 'VALIDATION_ERROR', id } }, { status: 422 }));
        await openDialog();
        submit();
        await waitFor(() => expect(toast.error).toHaveBeenCalledExactlyOnceWith(i18n.t(key)));
    });

    it('看回應、不看自己送了什麼：勾了，但伺服器說留著，就說沒有清', async () => {
        const dialog = await openDialog();
        fireEvent.click(option());
        submit();
        expect(await dialog.findByText(text('kept'))).toBeDefined();
    });

    it('之後按「查看結果」也說得出那次清了沒有', async () => {
        last = { state: 'done', agent_id: 'jin-soul', finished_at: 1767225600, report: withFolder(CLEARED) };
        render(<AgentDataResetCard />);
        fireEvent.click(await screen.findByRole('button', { name: i18n.t('settings.agent_reset.view_result') }));
        expect(await screen.findByText(text('cleared'))).toBeDefined();
    });

    it('DebugAgent 那次不寫：它的重置沒有這個勾，叫人再勾一次做不到', async () => {
        last = { state: 'done', agent_id: 'DebugAgent', finished_at: 1767225600, report: report({ agent_id: 'DebugAgent' }) };
        render(<AgentDataResetCard />);
        fireEvent.click(await screen.findByRole('button', { name: i18n.t('settings.agent_reset.view_result') }));
        const dialog = within(await screen.findByRole('dialog'));
        expect(dialog.getByText(/legacy/)).toBeDefined();  // 照舊列在刻意保留
        expect(dialog.queryByText(text('kept'))).toBeNull();
    });

    it('說明不再寫「歸檔」：寫舊對話會留著、靈魂還查得到', () => {
        const zh = zhTW.settings.agent_reset;
        expect(JSON.stringify(zh)).not.toContain('歸檔');
        expect(zh.intro).toMatch(/舊對話庫.*查得到/);
        expect(zh.old_conversations.keep_line).toMatch(/看不到裡面的照片/);
        expect(zh.old_conversations.kept).toMatch(/^舊對話庫沒有清：以前搬進去的舊對話（有的話）/);
        expect(zh.old_conversations.cleared).toMatch(/那份備份裡還有，更早的也可能有/);
        expect(zh.old_conversations.unfinished).toMatch(/還是清不掉.*伺服器日誌/);  // 唯讀的檔、連結，再做幾次都一樣
        const english = en.settings.agent_reset;
        expect([english.keep_list, english.scrub.keep_list, english.scrub.wont_clear].join()).not.toMatch(/archive/);
        expect(english.intro).toMatch(/old conversations.*look them up/i);
        expect(Object.keys(english.old_conversations)).toEqual(Object.keys(zh.old_conversations));
    });
});
