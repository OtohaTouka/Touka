/**
 * ADR-0348 修訂 B2（2026-12-08 被拒時的提示）：開關列的排版與文字。用真的翻譯：
 * 秒數、每分鐘次數、連續次數都由程式帶進翻譯，翻譯檔不寫死；提示整行顯示、放在常駐的 live region。
 */
import { describe, it, expect } from 'vitest';
import { render, screen } from '@testing-library/react';
import i18n from '@/lib/i18n';
import { TouchSwitch } from '../TouchSwitch';
import { MAX_TOUCH_PER_MINUTE, TOUCH_STREAK_LIMIT, TOUCH_WAIT_SECONDS } from '@/lib/artifacts/chatTouch';

const noop = () => {};

describe('TouchSwitch', () => {
  it('沒提示時說明最多兩行、全文在 title；提示整行顯示不截斷，放在常駐的 live region，取代說明', () => {
    const view = render(<TouchSwitch enabled onChange={noop} notice={null} />);
    const hint = i18n.t('artifacts.touch.hint', { seconds: TOUCH_WAIT_SECONDS, perMinute: MAX_TOUCH_PER_MINUTE });
    const hintEl = screen.getByText(hint);
    expect(hintEl).toHaveClass('basis-full', 'line-clamp-2');
    expect(hintEl).not.toHaveClass('truncate');
    expect(hintEl).toHaveAttribute('title', hint);
    const live = view.container.querySelector('[aria-live="polite"]');
    expect(live?.textContent).toBe('');

    view.rerender(<TouchSwitch enabled onChange={noop} notice="refocus" />);
    const noticeEl = screen.getByText(i18n.t('artifacts.touch.refocus', { seconds: TOUCH_WAIT_SECONDS }));
    expect(noticeEl).toBe(live);
    expect(noticeEl).toHaveClass('basis-full');
    expect(noticeEl).not.toHaveClass('truncate');
    expect(noticeEl).not.toHaveClass('line-clamp-2');
    expect(screen.queryByText(hint)).toBeNull();

    view.rerender(<TouchSwitch enabled={false} onChange={noop} notice="streak_off" />);
    expect(screen.getByText(i18n.t('artifacts.touch.streak_off', { limit: TOUCH_STREAK_LIMIT }))).toBe(live);
  });

  it.each(['zh-TW', 'en'])('%s：秒數與次數由程式帶進翻譯，不寫死', (lng) => {
    const t = i18n.getFixedT(lng);
    expect(t('artifacts.touch.refocus', { seconds: 97 })).toContain('97');
    const hint = t('artifacts.touch.hint', { seconds: 97, perMinute: 96 });
    expect(hint).toContain('97');
    expect(hint).toContain('96');
    expect(t('artifacts.touch.streak_off', { limit: 95 })).toContain('95');
  });
});
