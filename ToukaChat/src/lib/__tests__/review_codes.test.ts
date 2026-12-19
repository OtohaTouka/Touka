/**
 * ADR-0355：卡上的審查員分類碼——只收已知碼、第一句固定、每個翻譯鍵兩種語言都有。
 */
import { describe, expect, it } from 'vitest';
import zh from '@/locales/zh-TW/translation.json';
import en from '@/locales/en/translation.json';
import { REVIEW_CODE_TEXT, UNKNOWN_REVIEW_TEXT, isReviewCode, reviewCardText } from '../review_codes';
import { APPROVAL_STATS_LABEL_MAPS } from '@/components/sidebar/monitoring/ApprovalStats';

function lookup(catalog: unknown, key: string): unknown {
  return key.split('.').reduce<unknown>(
    (node, part) => (node && typeof node === 'object' ? (node as Record<string, unknown>)[part] : undefined),
    catalog,
  );
}

const cardKeys = [
  ...Object.values(REVIEW_CODE_TEXT).flatMap((v) => [v.lead, ...(v.detail ? [v.detail] : []), ...(v.quoteLabel ? [v.quoteLabel] : [])]),
  UNKNOWN_REVIEW_TEXT.lead,
  UNKNOWN_REVIEW_TEXT.quoteLabel!,
];
const statsKeys = APPROVAL_STATS_LABEL_MAPS.flatMap((map) => Object.values(map));

describe('review_codes（ADR-0355）', () => {
  it.each([...cardKeys, ...statsKeys])('翻譯鍵 %s 兩種語言都有', (key) => {
    expect(typeof lookup(zh, key)).toBe('string');
    expect(typeof lookup(en, key)).toBe('string');
  });

  it('只收已知碼；未知碼、非字串、物件內建名都不收', () => {
    expect(isReviewCode('p7_breaker')).toBe(true);
    expect(isReviewCode('model')).toBe(true);
    for (const bad of ['failed:timeout', 'P7_BREAKER', '', 'constructor', '__proto__', 'toString', 3, null, undefined, {}]) {
      expect(isReviewCode(bad)).toBe(false);
    }
  });

  it('沒看過的碼第一句固定、不附原文；model 與專案規則才附原文', () => {
    expect(reviewCardText('p7_breaker', 'breaker tripped')).toMatchObject({
      lead: 'chat.tool_approval_card.review_code.lead_not_seen', quote: false,
    });
    expect(reviewCardText('failed_not_sent', undefined)?.lead).toBe('chat.tool_approval_card.review_code.lead_not_seen');
    expect(reviewCardText('model', 'x')).toMatchObject({ lead: 'chat.tool_approval_card.review_code.lead_model', quote: true });
    expect(reviewCardText('project_rules', 'x')?.quote).toBe(true);
    expect(reviewCardText('failed_timeout', 'x')).toMatchObject({
      lead: 'chat.tool_approval_card.review_code.lead_no_verdict', quote: false,
    });
    // 審查途中人又說了話：固定一句，不附也不提審查員原本怎麼判
    expect(reviewCardText('interjected', 'x')).toEqual({
      lead: 'chat.tool_approval_card.review_code.lead_interjected', quote: false,
    });
    expect(lookup(zh, 'chat.tool_approval_card.review_code.lead_interjected')).not.toMatch(/放行|允許/);
    // 內部錯誤分不出有沒有送出：不能說「沒看過」
    expect(reviewCardText('failed_unknown', 'x')?.lead).toBe('chat.tool_approval_card.review_code.lead_no_verdict');
  });

  it('只有理由沒有碼：中性的第一句再附原文；兩個都沒有就不是審查員的卡', () => {
    expect(reviewCardText(undefined, 'old stream')).toBe(UNKNOWN_REVIEW_TEXT);
    expect(reviewCardText(undefined, undefined)).toBeNull();
    expect(reviewCardText(undefined, '')).toBeNull(); // 空理由不留一句沒有下文的話
    // 「其他」連有沒有送審都不知道：中性第一句，不說「沒看過」
    expect(reviewCardText('other', 'x')).toMatchObject({ lead: UNKNOWN_REVIEW_TEXT.lead, quote: true });
  });
});

describe('核准卡統計的分隔符（ADR-0355）', () => {
  it('英文用逗號，不混中文頓號', () => {
    expect(lookup(zh, 'sidebar.system_monitoring_view.approval_stats.list_separator')).toBe('、');
    expect(lookup(en, 'sidebar.system_monitoring_view.approval_stats.list_separator')).toBe(', ');
  });
});
