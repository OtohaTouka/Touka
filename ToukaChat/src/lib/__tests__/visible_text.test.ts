/**
 * ADR-0335 PR 2：開發者通道設定頁把看不見的字元換成看得見的跳脫碼（規則同命令列小工具）。
 */
import { describe, it, expect } from 'vitest';
import { ANNOUNCEMENT_KEEP, REPORT_KEEP, showHidden, showHiddenAndBlank } from '../visible_text';

const BS = String.fromCharCode(92);
const ch = (code: number) => String.fromCodePoint(code);
const short = (hex: string) => `${BS}u${hex}`;
const long = (hex: string) => `${BS}U${hex}`;

describe('showHiddenAndBlank（ADR-0357）', () => {
    it.each([0x3164, 0x2800, 0x115f, 0xffa0, 0x034f, 0x180b, 0x200b, 0x202e])('看起來是空白的 U+%i 也標出來', (code) => {
        expect(showHiddenAndBlank(`a${ch(code)}b`, REPORT_KEEP)).toBe(`a${short(code.toString(16).padStart(4, '0'))}b`);
    });

    it('一般文字、空白、全形空白與 keep 裡的照留', () => {
        const text = `以後 npm　不用問${BS}n\n${ch(0x1f600)} ❤${ch(0xfe0f)}`;
        expect(showHiddenAndBlank(text, `\n${ch(0xfe0f)}`)).toBe(text);
    });
});

describe('showHidden（ADR-0335 PR 2）', () => {
    it.each([
        ['Cc 控制字元', 0x07, short('0007')],
        ['Cc 刪除', 0x7f, short('007f')],
        ['Cf 零寬空白', 0x200b, short('200b')],
        ['Cf 改變顯示方向', 0x202e, short('202e')],
        ['Co 私用區', 0xe000, short('e000')],
        ['Cn 未指派', 0x0378, short('0378')],
        ['Zl 行分隔', 0x2028, short('2028')],
        ['Zp 段落分隔', 0x2029, short('2029')],
        ['BMP 最後一個（非字元）用 4 位', 0xffff, short('ffff')],
        ['BMP 外的 tag 字元', 0xe0041, long('000e0041')],
        ['異體字選擇符開頭', 0xfe00, short('fe00')],
        ['異體字選擇符結尾', 0xfe0f, short('fe0f')],
        ['補充異體字選擇符開頭', 0xe0100, long('000e0100')],
        ['補充異體字選擇符結尾', 0xe01ef, long('000e01ef')],
        ['補充異體字選擇符之後（未指派，依類別跳脫）', 0xe01f0, long('000e01f0')],
    ])('%s 換成跳脫碼', (_name, code, escaped) => {
        expect(showHidden(`a${ch(code)}b`, REPORT_KEEP)).toBe(`a${escaped}b`);
    });

    it('單獨的代理字元也跳脫', () => {
        expect(showHidden(`x${String.fromCharCode(0xd800)}y`, REPORT_KEEP)).toBe(`x${short('d800')}y`);
    });

    it('異體字選擇符範圍外的相鄰字元不動', () => {
        expect(showHidden(ch(0xfe10), REPORT_KEEP)).toBe(ch(0xfe10));
    });

    it('一般文字、中文、emoji 本體照留', () => {
        const text = `修好了 ok ${ch(0x1f600)} <b>粗</b>`;
        expect(showHidden(text, REPORT_KEEP)).toBe(text);
    });

    it('回報只保留換行，tab 也跳脫', () => {
        expect(showHidden('a\nb\tc', REPORT_KEEP)).toBe(`a\nb${short('0009')}c`);
    });

    it('公告保留換行與 tab', () => {
        expect(showHidden('a\nb\tc', ANNOUNCEMENT_KEEP)).toBe('a\nb\tc');
    });

    it('CRLF 先換成換行，單獨的 CR 照樣跳脫', () => {
        expect(showHidden('a\r\nb\rc', REPORT_KEEP)).toBe(`a\nb${short('000d')}c`);
    });
});
