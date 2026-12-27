/**
 * 「系統當時想起」那一行（ADR-0383）：後端組好、存在小提示的 note 裡，組歷史時原樣接在回覆前面，過幾輪
 * 靈魂才查得到依據。這裡只核對樣子，不組字；存檔的樹是瀏覽器寫的，樣子不對就不加。
 * 和後端 utils/recalled_note.py 同一條樣式（__tests__/toolRecords.golden.json 的 recalled 鎖住）。
 */
import { SPACE_CLASS } from './toolRecords';

const WORD = `提過「[^「」〔〕；${SPACE_CLASS}]{1,20}」[0-9]{1,7} 次`;
const ONE = `(?:(?:[0-9]{4}/[0-9]{2}/[0-9]{2}|日期不明) #[0-9a-f]{16}|${WORD})`;
const NOTE_RE = new RegExp(`^〔系統當時想起（系統附加，回覆時不要寫這段）：${ONE}(?:；${ONE}){0,4}〕$`, 'u');

/** 這則回覆的那一行；沒有、或樣子不對回空字串。 */
export function recalledNote(notices: unknown): string {
  const found = Array.isArray(notices) ? notices.find(one => one?.kind === 'recalled') : undefined;
  const note: unknown = found?.params?.note;
  return typeof note === 'string' && NOTE_RE.test(note) ? note : '';
}
