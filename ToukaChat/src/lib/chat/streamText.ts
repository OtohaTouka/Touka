/**
 * 一筆串流資料帶的回覆文字（chat-readability A2）。
 *
 * dispatchSseLine 用它決定什麼接進回覆；工具步驟的文字位置（textAt）就是「到那時接進了多少字」。
 * 後端存檔用 ToukaProxy/src/utils/text_position.py 的 sse_text_delta 算同一件事，兩邊規則一致
 * （黃金案例 __tests__/toolTimeline.golden.json 共用）：
 * - reasoning_content 是非空字串的整塊不算（思考另走 onThinking；不是字串的當沒有思考，
 *   兩端才不會因為 Python 與 JS 的真假值不同而分歧）；
 * - choices[0].delta.content 是非空字串才算；
 * - content_block_delta 的 delta.text 是字串才算。
 */

type Obj = Record<string, unknown>;

const isObj = (value: unknown): value is Obj =>
  typeof value === 'object' && value !== null && !Array.isArray(value);

/** 思考片段：非空字串才算（dispatchSseLine 與 sseTextDelta 共用）。 */
export function isReasoning(value: unknown): value is string {
  return typeof value === 'string' && value.length > 0;
}

export function sseTextDelta(payload: unknown): string {
  if (!isObj(payload)) return '';
  const { choices } = payload;
  if (Array.isArray(choices) && choices.length > 0) {
    const first: unknown = choices[0];
    const delta = isObj(first) ? first.delta : undefined;
    if (isObj(delta)) {
      if (isReasoning(delta.reasoning_content)) return '';
      if (typeof delta.content === 'string' && delta.content) return delta.content;
    }
  }
  if (payload.type === 'content_block_delta') {
    const delta = payload.delta;
    if (isObj(delta) && typeof delta.text === 'string') return delta.text;
  }
  return '';
}
