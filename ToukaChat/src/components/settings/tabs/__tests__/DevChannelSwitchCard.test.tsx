import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import React from 'react';
import i18n from '@/lib/i18n';

type Status = { enabled: boolean; enabled_by: string | null; enabled_at: number | null; has_credential: boolean };
type Result = { ok: true } | { ok: false; code?: string };

const channel = {
    status: null as Status | null,
    failed: false,
    token: null as string | null,
    busy: false,
    setSwitch: vi.fn(async (_enabled: boolean): Promise<Result> => ({ ok: true })),
    createCredential: vi.fn(async (): Promise<Result> => ({ ok: true })),
    revokeCredential: vi.fn(async (): Promise<Result> => ({ ok: true })),
    hideToken: vi.fn(),
    reload: vi.fn(async () => undefined),
};
vi.mock('@/hooks/settings/useDevChannel', () => ({ useDevChannel: () => channel }));
vi.mock('@/contexts/AuthContext', () => ({ useAuth: () => ({ user: { id: 'me' } }) }));
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

import { toast } from 'sonner';
import { DevChannelSwitchCard } from '../DevChannelSwitchCard';

const OFF: Status = { enabled: false, enabled_by: null, enabled_at: null, has_credential: false };
const MINE: Status = { enabled: true, enabled_by: 'me', enabled_at: 1_800_000_000, has_credential: false };
const OTHERS: Status = { ...MINE, enabled_by: 'other' };

const TURN_ON = '打開後，你擁有的靈魂會多一個回報工具；開發者要用你產生的憑證才能讀回報、發公告。';
const TOOLS_MOVE = '目前由別的管理員開啟；改由你開啟後，回報工具改給你擁有的靈魂用。';
const REVOKES = '現在的開發者憑證會作廢，要由你重新產生。';

describe('DevChannelSwitchCard（ADR-0335 PR 2）', () => {
    beforeEach(() => {
        vi.clearAllMocks();
        channel.status = OFF;
        channel.failed = false;
        channel.token = null;
        channel.busy = false;
        channel.setSwitch.mockResolvedValue({ ok: true });
        channel.createCredential.mockResolvedValue({ ok: true });
        channel.revokeCredential.mockResolvedValue({ ok: true });
    });

    it('讀不到狀態：照實說，只給重新讀取', () => {
        channel.status = MINE;
        channel.failed = true;
        render(<DevChannelSwitchCard />);
        expect(screen.getByText('讀不到開發者通道的狀態，請稍後再試。')).toBeDefined();
        expect(screen.getAllByRole('button').map((b) => b.textContent)).toEqual(['重新讀取']);
        fireEvent.click(screen.getByRole('button', { name: '重新讀取' }));
        expect(channel.reload).toHaveBeenCalledOnce();
    });

    it('開啟者編號裡看不見的字元也顯示出來', () => {
        channel.status = { ...OTHERS, enabled_by: `ev${String.fromCodePoint(0x202e)}il` };
        render(<DevChannelSwitchCard />);
        const text = document.body.textContent ?? '';
        expect(text).not.toContain(String.fromCodePoint(0x202e));
        expect(text).toContain(`ev${String.fromCharCode(92)}u202eil`);
    });

    it('開啟者不明（檔案被改過）但開著、有憑證：照換人處理', () => {
        channel.status = { ...MINE, enabled_by: null, has_credential: true };
        render(<DevChannelSwitchCard />);
        expect(screen.queryByRole('button', { name: '重新產生憑證' })).toBeNull();
        fireEvent.click(screen.getByRole('button', { name: '改由我開啟' }));
        expect(screen.getByText(TOOLS_MOVE)).toBeDefined();
        expect(screen.getByText(REVOKES)).toBeDefined();
    });

    it('關著：打開要先確認並說明後果，確認後才送', async () => {
        render(<DevChannelSwitchCard />);
        expect(screen.getByText('目前關著：靈魂沒有回報工具，開發者憑證也沒有用。')).toBeDefined();
        fireEvent.click(screen.getByRole('button', { name: '打開' }));
        expect(channel.setSwitch).not.toHaveBeenCalled();
        expect(screen.getByText(TURN_ON)).toBeDefined();
        expect(screen.queryByText(TOOLS_MOVE)).toBeNull();
        expect(screen.queryByText(REVOKES)).toBeNull();
        fireEvent.click(screen.getByRole('button', { name: '確定' }));
        await waitFor(() => expect(channel.setSwitch).toHaveBeenCalledWith(true));
    });

    it('取消確認就不送', () => {
        render(<DevChannelSwitchCard />);
        fireEvent.click(screen.getByRole('button', { name: '打開' }));
        fireEvent.click(screen.getByRole('button', { name: '取消' }));
        expect(screen.queryByText(TURN_ON)).toBeNull();
        expect(channel.setSwitch).not.toHaveBeenCalled();
    });

    it('關著、但別的管理員留著憑證：打開會說憑證作廢（不說工具搬家）', () => {
        channel.status = { ...OFF, enabled_by: 'other', has_credential: true };
        render(<DevChannelSwitchCard />);
        fireEvent.click(screen.getByRole('button', { name: '打開' }));
        expect(screen.getByText(REVOKES)).toBeDefined();
        expect(screen.queryByText(TOOLS_MOVE)).toBeNull();
    });

    it('別的管理員開著、還沒有憑證：改由我開啟會說工具搬家（不說憑證作廢）', async () => {
        channel.status = OTHERS;
        render(<DevChannelSwitchCard />);
        expect(screen.queryByRole('button', { name: '產生憑證' })).toBeNull();
        fireEvent.click(screen.getByRole('button', { name: '改由我開啟' }));
        expect(screen.getByText(TOOLS_MOVE)).toBeDefined();
        expect(screen.queryByText(REVOKES)).toBeNull();
        fireEvent.click(screen.getByRole('button', { name: '確定' }));
        await waitFor(() => expect(channel.setSwitch).toHaveBeenCalledWith(true));
    });

    it('別的管理員開著、有憑證：兩句都說', () => {
        channel.status = { ...OTHERS, has_credential: true };
        render(<DevChannelSwitchCard />);
        fireEvent.click(screen.getByRole('button', { name: '改由我開啟' }));
        expect(screen.getByText(TOOLS_MOVE)).toBeDefined();
        expect(screen.getByText(REVOKES)).toBeDefined();
    });

    it('關閉直接送，旁邊常駐提醒', async () => {
        channel.status = MINE;
        render(<DevChannelSwitchCard />);
        expect(screen.getByText('關閉只是暫停，憑證會留著；憑證外洩時要按「作廢憑證」。')).toBeDefined();
        fireEvent.click(screen.getByRole('button', { name: '關閉' }));
        await waitFor(() => expect(channel.setSwitch).toHaveBeenCalledWith(false));
    });

    it('自己開著、還沒有憑證：直接產生', async () => {
        channel.status = MINE;
        render(<DevChannelSwitchCard />);
        expect(screen.queryByRole('button', { name: '作廢憑證' })).toBeNull();
        fireEvent.click(screen.getByRole('button', { name: '產生憑證' }));
        await waitFor(() => expect(channel.createCredential).toHaveBeenCalledOnce());
    });

    it('已有憑證：重新產生與作廢都要先確認', async () => {
        channel.status = { ...MINE, has_credential: true };
        render(<DevChannelSwitchCard />);
        fireEvent.click(screen.getByRole('button', { name: '重新產生憑證' }));
        expect(channel.createCredential).not.toHaveBeenCalled();
        expect(screen.getByText('重新產生後，舊的憑證立刻失效。')).toBeDefined();
        fireEvent.click(screen.getByRole('button', { name: '確定' }));
        await waitFor(() => expect(channel.createCredential).toHaveBeenCalledOnce());

        fireEvent.click(screen.getByRole('button', { name: '作廢憑證' }));
        expect(channel.revokeCredential).not.toHaveBeenCalled();
        expect(screen.getByText('作廢後，開發者不能再讀回報、發公告，直到重新產生。')).toBeDefined();
        fireEvent.click(screen.getByRole('button', { name: '確定' }));
        await waitFor(() => expect(channel.revokeCredential).toHaveBeenCalledOnce());
    });

    it('關著時任何管理員都能作廢留著的憑證', () => {
        channel.status = { ...OFF, enabled_by: 'other', has_credential: true };
        render(<DevChannelSwitchCard />);
        expect(screen.getByRole('button', { name: '作廢憑證' })).toBeDefined();
    });

    it('明文只顯示一次：可複製、可隱藏', async () => {
        const writeText = vi.fn(async () => undefined);
        Object.assign(navigator, { clipboard: { writeText } });
        channel.status = { ...MINE, has_credential: true };
        channel.token = 'tok_secret_value';
        render(<DevChannelSwitchCard />);
        expect(screen.getByText('tok_secret_value')).toBeDefined();
        expect(screen.getByText('複製過的內容可能留在系統的剪貼簿歷程。')).toBeDefined();
        fireEvent.click(screen.getByRole('button', { name: '複製' }));
        await waitFor(() => expect(writeText).toHaveBeenCalledWith('tok_secret_value'));
        fireEvent.click(screen.getByRole('button', { name: '我已存好，隱藏' }));
        expect(channel.hideToken).toHaveBeenCalledOnce();
    });

    it.each([
        ['DEV_CHANNEL_NOT_ENABLER', '只有打開開發者通道的管理員可以產生憑證。'],
        ['DEV_CHANNEL_SWITCH_OFF', '開發者通道沒有打開，不能產生憑證。'],
        ['DEV_CHANNEL_BUSY', '開發者通道正忙，請稍後再試。'],
    ])('失敗時照錯誤碼 %s 說原因', async (code, message) => {
        channel.status = MINE;
        channel.createCredential.mockResolvedValue({ ok: false, code });
        render(<DevChannelSwitchCard />);
        fireEvent.click(screen.getByRole('button', { name: '產生憑證' }));
        await waitFor(() => expect(toast.error).toHaveBeenCalledWith(message));
    });

    it('沒有錯誤碼時用一般的失敗訊息', async () => {
        channel.status = MINE;
        channel.setSwitch.mockResolvedValue({ ok: false });
        render(<DevChannelSwitchCard />);
        fireEvent.click(screen.getByRole('button', { name: '關閉' }));
        const generic = i18n.t('settings.dev_channel_tab.action_failed');
        expect(generic).not.toBe('settings.dev_channel_tab.action_failed'); // 翻譯鍵存在
        await waitFor(() => expect(toast.error).toHaveBeenCalledWith(generic));
    });
});
