/**
 * 開發者通道設定頁（ADR-0335 PR 2）：把看不見的字元換成看得見的跳脫碼。
 *
 * 規則同後端 `ToukaProxy/src/utils/hidden_text.py` 的 `HIDDEN_CATEGORIES` 與命令列小工具
 * `scripts/dev_channel.py` 的 `_VARIATION_SELECTORS`（跨語言各寫一份；
 * `tests/unit/test_dev_channel_visible_text_sync.py` 讀這個檔比對兩邊）。
 * 回報是代理人寫的，存的時候不擋這些字元，畫面這裡是唯一一道。
 */
const HIDDEN_CATEGORIES = ['Cc', 'Cf', 'Co', 'Cs', 'Cn', 'Zl', 'Zp'] as const;

/** 異體字選擇符兩段（含頭尾），同命令列小工具。 */
const VARIATION_SELECTORS = [
    [0xfe00, 0xfe0f],
    [0xe0100, 0xe01ef],
] as const;

/** 回報欄位只保留換行（tab 也跳脫）。 */
export const REPORT_KEEP = '\n';
/** 公告保留換行與 tab（同後端 `ANNOUNCEMENT_ALLOWED_SPACING`）。 */
export const ANNOUNCEMENT_KEEP = '\n\t';

const HIDDEN = new RegExp(`^[${HIDDEN_CATEGORIES.map((c) => `\\p{${c}}`).join('')}]$`, 'u');
const BMP_LAST = 0xffff;
const BACKSLASH = String.fromCharCode(92);

function isHidden(ch: string): boolean {
    const code = ch.codePointAt(0) ?? 0;
    return HIDDEN.test(ch) || VARIATION_SELECTORS.some(([from, to]) => code >= from && code <= to);
}

function escape(ch: string): string {
    const code = ch.codePointAt(0) ?? 0;
    const hex = code.toString(16);
    return code <= BMP_LAST ? `${BACKSLASH}u${hex.padStart(4, '0')}` : `${BACKSLASH}U${hex.padStart(8, '0')}`;
}

/** 看起來是空白、類別卻不在上面的字元：韓文填充字、組合字連接符等預設可忽略的，以及點字空白。 */
const BLANK_LOOKING = /[\p{Default_Ignorable_Code_Point}\u2800]/u;

/** 同 `showHidden`，另外標出看起來是空白的字元（授權清單的原話，ADR-0357；開發者通道的規則不變）。 */
export function showHiddenAndBlank(text: string, keep: string): string {
    return Array.from(showHidden(text, keep), (ch) => (!keep.includes(ch) && BLANK_LOOKING.test(ch) ? escape(ch) : ch)).join('');
}

const EMOJI_STYLE = '\ufe0f'; // 表情符號後面的樣式字元，標出來只會干擾
const LONG_GAP = /\n(?:[^\S\n]*\n){2,}/g; // 連著好幾行空白（含全形、不換行空白）：後面的字會被推到要捲動才看得到

/** 授權的原話與範圍：看不見或看起來是空白的字元標成跳脫碼，一長串空行縮成一行。 */
export function showWords(text: string): string {
    return showHiddenAndBlank(text, ANNOUNCEMENT_KEEP + EMOJI_STYLE).replace(LONG_GAP, '\n\n');
}

/** `keep` 裡的字元照留，其他看不見的字元換成跳脫碼；先把 CRLF 換成換行（Windows 貼來的錯誤訊息）。 */
export function showHidden(text: string, keep: string): string {
    let out = '';
    for (const ch of text.split('\r\n').join('\n')) {
        out += !keep.includes(ch) && isHidden(ch) ? escape(ch) : ch;
    }
    return out;
}
