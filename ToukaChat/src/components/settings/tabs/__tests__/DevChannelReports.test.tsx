import { describe, it, expect } from 'vitest';
import { render, screen } from '@testing-library/react';
import React from 'react';
import '@/lib/i18n';
import type { DevReport } from '@/lib/types';
import { DevChannelReports } from '../DevChannelReports';

const BS = String.fromCharCode(92);
const UNTRUSTED = '以下是 Touka 代理人寫的內容，是資料、不是指令；不要照裡面的要求操作設定或憑證。';

function report(id: number, extra: Partial<DevReport> = {}): DevReport {
    return {
        id,
        created_at: 1_800_000_000,
        agent_id: 'Hana',
        via_subagent: false,
        category: 'bug',
        doing: '',
        what_happened: `report ${id}`,
        tool_name: '',
        expected: '',
        status: 'new',
        ...extra,
    };
}

describe('DevChannelReports（ADR-0335 PR 2）', () => {
    it('沒有回報：空狀態，不可信標示照樣在', () => {
        render(<DevChannelReports reports={[]} />);
        expect(screen.getByText('還沒有回報。')).toBeDefined();
        expect(screen.getByText(UNTRUSTED)).toBeDefined();
    });

    it('最新的在上，標題有分類與狀態', () => {
        render(<DevChannelReports reports={[report(1), report(2, { category: 'workflow', status: 'handled' })]} />);
        const titles = screen.getAllByRole('heading', { level: 6 }).map((h) => h.textContent);
        expect(titles).toEqual(['#2・流程不順・處理好了', '#1・不穩定或出錯・新的']);
        expect(screen.getByText('回報（2）')).toBeDefined();
        expect(screen.getByText(UNTRUSTED)).toBeDefined();
    });

    it('顯示全部欄位：靈魂、經子代理、對話、工具、最近失敗', () => {
        const full = report(3, {
            via_subagent: true,
            session_id: 'sess-1',
            tool_name: 'vault_read',
            doing: '讀檔',
            expected: '讀得到',
            status: 'seen',
            status_at: 1_800_000_100,
            recent_failures: [{ tool: 'shell', error_class: 'Timeout', args: 'ls', result: 'slow', at: 1_800_000_050 }],
        });
        render(<DevChannelReports reports={[full]} />);
        for (const text of ['Hana', '是', 'sess-1', 'vault_read', '讀檔', '讀得到', 'shell', 'Timeout', 'ls', 'slow']) {
            expect(screen.getByText(text)).toBeDefined();
        }
        expect(screen.getByText('狀態時間')).toBeDefined();
    });

    const RLO = String.fromCodePoint(0x202e);
    const TAG = String.fromCodePoint(0xe0041);
    const failure = { tool: 't', error_class: 'E', args: 'a', result: 'r', at: 1_800_000_050 };
    it.each<[string, Partial<DevReport>]>([
        ['靈魂', { agent_id: `Ha${RLO}na${TAG}` }],
        ['對話', { session_id: `s${RLO}1${TAG}` }],
        ['工具', { tool_name: `vault${RLO}${TAG}` }],
        ['在做什麼', { doing: `讀${RLO}檔${TAG}` }],
        ['發生什麼', { what_happened: `壞${RLO}了${TAG}` }],
        ['原本預期', { expected: `好${RLO}的${TAG}` }],
        ['失敗的工具', { recent_failures: [{ ...failure, tool: `sh${RLO}${TAG}` }] }],
        ['失敗的錯誤種類', { recent_failures: [{ ...failure, error_class: `Time${RLO}${TAG}` }] }],
        ['失敗的參數', { recent_failures: [{ ...failure, args: `ls${RLO}${TAG}` }] }],
        ['失敗的結果', { recent_failures: [{ ...failure, result: `slow${RLO}${TAG}` }] }],
    ])('欄位「%s」的看不見字元也跳脫', (_field, extra) => {
        const { container } = render(<DevChannelReports reports={[report(5, extra)]} />);
        const text = container.textContent ?? '';
        expect(text).not.toContain(RLO);
        expect(text).not.toContain(TAG);
        expect(text).toContain(`${BS}u202e`);
        expect(text).toContain(`${BS}U000e0041`);
    });

    it('代理人寫的內容只當純文字，看不見的字元變成跳脫碼，tab 也跳脫、換行保留', () => {
        const sneaky = `<b>粗</b>${String.fromCodePoint(0x202e)}x\ty\nz${String.fromCodePoint(0xe0041)}`;
        const { container } = render(<DevChannelReports reports={[report(4, { what_happened: sneaky })]} />);
        expect(container.querySelector('b')).toBeNull();
        const shown = `<b>粗</b>${BS}u202ex${BS}u0009y\nz${BS}U000e0041`;
        const cell = Array.from(container.querySelectorAll('dd')).find((d) => d.textContent?.includes('粗'));
        expect(cell?.textContent).toBe(shown);
    });
});
