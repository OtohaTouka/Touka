/**
 * 審查員分類碼在卡上怎麼寫（ADR-0355）。
 *
 * 卡上第一句一律是固定文字，不誘導人按核准：審查員的理由是模型寫的字，可能引用代理人寫在參數裡的說法。
 * 對照表用 `Record<ReviewCode, …>` 窮舉——後端加碼時型別檢查會失敗，直到這裡和翻譯都補上。
 */
import type { ReviewCode } from '@/lib/types';

interface ReviewCodeText {
  /** 第一句（固定） */
  lead: string;
  /** 第二句：原因（沒有就不寫） */
  detail?: string;
  /** 是否附審查員（模型）寫的原文 */
  quote: boolean;
  /** 原文前面的說明（第一句沒有說是誰寫的時候才需要） */
  quoteLabel?: string;
}

const QUOTE_LABEL = 'chat.tool_approval_card.review_code.quote_label';
const NOT_SEEN = 'chat.tool_approval_card.review_code.lead_not_seen';
const NO_VERDICT = 'chat.tool_approval_card.review_code.lead_no_verdict';
const detail = (code: ReviewCode) => `chat.tool_approval_card.review_code.detail.${code}`;
const notSeen = (code: ReviewCode): ReviewCodeText => ({ lead: NOT_SEEN, detail: detail(code), quote: false });
const noVerdict = (code: ReviewCode): ReviewCodeText => ({ lead: NO_VERDICT, detail: detail(code), quote: false });

export const REVIEW_CODE_TEXT: Record<ReviewCode, ReviewCodeText> = {
  model: { lead: 'chat.tool_approval_card.review_code.lead_model', quote: true },
  project_rules: { lead: 'chat.tool_approval_card.review_code.lead_project_rules', quote: true },
  // 審查途中人又說了話：不提審查員原本怎麼判，免得看起來像替這個動作背書
  interjected: { lead: 'chat.tool_approval_card.review_code.lead_interjected', quote: false },
  // 審查途中這段對話的專案或它的資料夾換了：同樣不提原本怎麼判
  scope_changed: { lead: 'chat.tool_approval_card.review_code.lead_scope_changed', quote: false },
  project_rules_unreadable: { lead: 'chat.tool_approval_card.review_code.lead_rules_unavailable', quote: false },
  project_rules_failed: { lead: 'chat.tool_approval_card.review_code.lead_rules_unavailable', quote: false },
  failed_timeout: noVerdict('failed_timeout'),
  failed_unparseable: noVerdict('failed_unparseable'),
  failed_other: noVerdict('failed_other'),
  headless_terminal: notSeen('headless_terminal'),
  headless_tool: notSeen('headless_tool'),
  unconfigured: notSeen('unconfigured'),
  unwired: notSeen('unwired'),
  busy: notSeen('busy'),
  stopped: notSeen('stopped'),
  action_too_large: notSeen('action_too_large'),
  p7_breaker: notSeen('p7_breaker'),
  p7_breaker_total: notSeen('p7_breaker_total'),
  p7_no_parent_turn: notSeen('p7_no_parent_turn'),
  failed_not_sent: notSeen('failed_not_sent'),
  failed_unknown: noVerdict('failed_unknown'), // 分不出有沒有送出：不能說「沒看過」
  // 「其他」連有沒有送審都不知道：用中性的第一句，不說「沒看過」
  other: { lead: 'chat.tool_approval_card.review_code.lead_unknown', detail: detail('other'), quote: true, quoteLabel: QUOTE_LABEL },
};

/** 不認得的碼、或只有理由沒有碼（例如舊串流重播）：中性的第一句，再附原文 */
export const UNKNOWN_REVIEW_TEXT: ReviewCodeText = {
  lead: 'chat.tool_approval_card.review_code.lead_unknown',
  quote: true,
  quoteLabel: QUOTE_LABEL,
};

/** 只收後端封閉集合裡的碼；其他一律當沒有碼 */
export function isReviewCode(value: unknown): value is ReviewCode {
  return typeof value === 'string' && Object.hasOwn(REVIEW_CODE_TEXT, value);
}

/** 卡上該怎麼寫；沒有碼也沒有理由（不是審查員轉人的卡，或理由是空的）回 null */
export function reviewCardText(code: ReviewCode | undefined, reason: string | undefined): ReviewCodeText | null {
  if (code !== undefined) return REVIEW_CODE_TEXT[code];
  return reason ? UNKNOWN_REVIEW_TEXT : null;  // 空字串也算沒有：不留一句沒有下文的話
}
