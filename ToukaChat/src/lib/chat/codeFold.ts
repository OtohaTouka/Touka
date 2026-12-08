/**
 * 對話裡很長的程式碼區塊預設收起（codeblock-collapse）：超過門檻的只顯示開頭幾行，複製、套用照舊用全文。
 *
 * 展開過的區塊記在這個分頁的記憶體（Virtuoso 捲出畫面再回來會重新掛載）。鍵是訊息 id 加區塊在 Markdown 裡的
 * 位置，不含程式碼內容；重新整理就不見，換帳號、換後端、登出時清掉，最多記 MAX_REMEMBERED_EXPANDED 個。
 */
import { subscribeCredentialScope } from '@/lib/connections';

/** 超過這個行數才收起。 */
export const CODE_FOLD_MAX_LINES = 30;
/** 收起時顯示的行數。 */
export const CODE_FOLD_PREVIEW_LINES = 15;
/** 最多記幾個展開過的區塊；超過就丟最早記的。 */
export const MAX_REMEMBERED_EXPANDED = 200;

export interface CodeFold {
  lineCount: number;
  foldable: boolean;
  /** 收起時顯示的文字；不能收起時就是全文。 */
  preview: string;
}

export function foldCode(code: string): CodeFold {
  const lines = code.split('\n');
  const foldable = lines.length > CODE_FOLD_MAX_LINES;
  return { lineCount: lines.length, foldable, preview: foldable ? lines.slice(0, CODE_FOLD_PREVIEW_LINES).join('\n') : code };
}

const expandedBlocks = new Set<string>();
let listening = false;

export function wasExpanded(key: string): boolean {
  return expandedBlocks.has(key);
}

export function rememberExpanded(key: string, expanded: boolean): void {
  if (!listening) {
    listening = true;
    subscribeCredentialScope(() => expandedBlocks.clear());
  }
  expandedBlocks.delete(key);
  if (!expanded) return;
  expandedBlocks.add(key);
  if (expandedBlocks.size > MAX_REMEMBERED_EXPANDED) {
    const oldest = expandedBlocks.values().next().value;
    if (oldest !== undefined) expandedBlocks.delete(oldest);
  }
}
