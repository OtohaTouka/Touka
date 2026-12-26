/**
 * ADR-0383：送出一份工作區設定之後說的話。不認得的代碼要說不確定，不能說成沒有做；
 * 別的分頁送的只說還要人管的。後端的每個代碼都有一句，由 `test_local_protocol_parity.py` 對。
 */
import i18next, { type TFunction } from 'i18next';
import { describe, expect, it } from 'vitest';
import '@/lib/i18n';
import type { ShownWorkspace, WorkspaceRefusal } from '@/hooks/settings/useLocalWorkspace';
import { REASONS, refusalText, workspaceLines } from '../local_workspace_words';

const LANGUAGES = ['zh-TW', 'en'] as const;
const zh = i18next.getFixedT('zh-TW');
const DONE: ShownWorkspace = {
    ticket: 't', state: 'done', code: null, id: 'k', name: 'ComfyUI', adding: true, souls_saved: null, mine: true, program: false,
};
const lines = (more: Partial<ShownWorkspace>, t: TFunction = zh) => workspaceLines(t, { ...DONE, ...more });

describe('做到哪裡', () => {
    it('等人按、檢查中各一句，寫得出是哪一個', () => {
        expect(lines({ state: 'asking' })).toEqual([expect.stringMatching(/「ComfyUI」已經送給小幫手.*5 分鐘內/)]);
        expect(lines({ state: 'checking' })).toEqual([expect.stringMatching(/「ComfyUI」.*正在檢查.*再按一次/)]);
    });

    it('做好了：新增與放寬說法不同；可以跑程式的再說租約', () => {
        expect(lines({})).toEqual(['「ComfyUI」開放好了。']);
        expect(lines({ adding: false })).toEqual(['「ComfyUI」改好了。']);
        expect(lines({ souls_saved: true, program: true })).toEqual(['「ComfyUI」開放好了。', expect.stringMatching(/開始租約/)]);
    });

    it('做好了但靈魂沒存好：一定要說；不是這一頁送的，好的就不說', () => {
        expect(lines({ souls_saved: false })).toEqual(['「ComfyUI」開放好了。', expect.stringMatching(/沒有存好.*選靈魂/)]);
        expect(lines({ mine: false, souls_saved: true, program: true })).toEqual([]);
        expect(lines({ mine: false })).toEqual([]);
        expect(lines({ mine: false, souls_saved: false, program: true })).toEqual([
            '「ComfyUI」開放好了。', expect.stringMatching(/沒有存好/),
        ]);
    });

    it.each(LANGUAGES)('沒有做的（%s）：每個代碼都說出原因，放寬的不說成沒有開放', (language) => {
        const t = i18next.getFixedT(language);
        const seen = Object.keys(REASONS).map((code) => {
            const [text, ...rest] = lines({ state: 'not_done', code }, t);
            expect(rest).toEqual([]);
            expect(text).toContain('ComfyUI');
            expect(text).not.toMatch(/local_helper_tab|\{\{/);
            expect(lines({ state: 'not_done', code, adding: false }, t)[0]).not.toBe(text);
            return text;
        });
        expect(new Set(seen).size).toBeGreaterThan(20);
        expect(lines({ state: 'not_done', code: null }, t)[0]).not.toMatch(/local_helper_tab/);
    });

    it('按了同意卻沒做成（沒有代碼）：請人看小幫手的視窗', () => {
        expect(lines({ state: 'not_done', code: null })).toEqual(['上次送的「ComfyUI」沒有開放。你按了同意，但沒有做成；原因寫在小幫手的視窗。']);
    });

    it.each([
        ['不確定', { state: 'unsure', code: null }],
        ['不確定，帶著代碼', { state: 'unsure', code: 'result_unknown' }],
        ['沒看過的代碼', { state: 'not_done', code: 'something_new' }],
        ['物件內建的名字', { state: 'not_done', code: 'constructor' }],
    ] as const)('%s：說不確定，不說沒有開放、沒有改', (_, more) => {
        for (const adding of [true, false]) {
            const [text] = lines({ ...more, adding });
            expect(text).toMatch(/^不確定上次送的「ComfyUI」/);
            expect(text).toMatch(/請看小幫手的視窗/);
            expect(text).not.toMatch(/沒有開放|沒有改。/);
        }
    });
});

describe('沒有送出', () => {
    it.each<[string, WorkspaceRefusal, RegExp]>([
        ['名單上已經有', { kind: 'not_done', code: 'workspace_listed' }, /^沒有送出。這個資料夾已經在開放的名單上/],
        ['小幫手在忙別的', { kind: 'not_done', code: 'approval_busy' }, /正在開放或整理另一個資料夾/],
        ['上一件還沒結束', { kind: 'not_done', code: 'workspace_busy' }, /^沒有送出。上一件還沒結束/],
        ['路徑', { kind: 'invalid' }, /^沒有送出。路徑裡有不能用的字元/],
        ['不是配對的人', { kind: 'refused', code: 'LOCAL_HELPER_NOT_PAIRED_HUMAN' }, /^沒有送出。只有產生配對碼的人可以送出/],
        ['沒配對', { kind: 'refused', code: 'LOCAL_HELPER_NOT_PAIRED' }, /^沒有送出。還沒配對/],
        ['本人驗證', { kind: 'refused', code: 'AUTH_STEP_UP_REQUIRED' }, /^沒有送出。這個帳號打開了本人驗證/],
        ['靈魂不能用', { kind: 'refused', code: 'LOCAL_HELPER_SOUL_NOT_ALLOWED' }, /^沒有送出。這個靈魂不能用你電腦上的資料夾/],
        ['沒說為什麼', { kind: 'refused', code: null }, /^沒有送出。沒有權限/],
        ['沒看過的代碼', { kind: 'not_done', code: 'something_new' }, /不確定/],
    ])('%s', (_, refusal, expected) => {
        expect(refusalText(zh, refusal)).toMatch(expected);
    });

    it('沒收到回覆：不說沒有送出', () => {
        expect(refusalText(zh, { kind: 'failed' })).toMatch(/^沒有收到結果。如果小幫手跳出視窗，請在那邊決定/);
    });
});
