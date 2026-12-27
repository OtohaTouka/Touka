/**
 * 「系統當時想起」那一行（ADR-0385）：後端組好、存在小提示的 note 裡，組歷史時原樣接在回覆前面，過幾輪
 * 靈魂才查得到依據。這裡只核對樣子，不組字；存檔的樹是瀏覽器寫的，不是後端寫得出來的樣子就不加。
 * 和後端 utils/recalled_note.py 同一條樣式（__tests__/toolRecords.golden.json 的 recalled 鎖住）。
 */
const DATE = '(?:[0-9]{4}/[0-9]{2}/[0-9]{2}|日期不明)';
const NEXT = '(?:；(?!〕)|(?=〕))';
const WORD = '提過「(?:[㐀-鿿]{2}|[a-z0-9_]{2,20}|[0-9]{1,2}(?:月|/[0-9]{1,2}))」[0-9]{1,7} 次';
const NOTE_RE = new RegExp(`^〔系統當時想起（系統附加，回覆時不要寫這段）：(?!〕)(?:${DATE}(?:～${DATE})? 的對話${NEXT})?(?:${DATE} #[0-9a-f]{16}${NEXT}){0,4}(?:你記下的 ${DATE}${NEXT}){0,2}(?:${WORD})?〕$`, 'u');

/** 這則回覆的那一行；沒有、或樣子不對回空字串。 */
export function recalledNote(notices: unknown): string {
  const found = Array.isArray(notices) ? notices.find(one => one?.kind === 'recalled') : undefined;
  const note: unknown = found?.params?.note;
  return typeof note === 'string' && NOTE_RE.test(note) ? note : '';
}
