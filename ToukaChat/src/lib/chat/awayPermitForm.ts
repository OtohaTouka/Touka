/** 開離開許可的表單（ADR-0374）：還沒送出的字，和送得出去的內容。 */
import type { AwayPermitOpenRequest } from '@/lib/types';

export interface AwayPermitForm {
  goal: string;
  max_total_usd: string;
  hours: string;
  max_rounds: string;
}

/** 目標與金額一定從空白開始：目標是審查員的依據，不能預填靈魂寫的字。 */
export const EMPTY_FORM: AwayPermitForm = { goal: '', max_total_usd: '', hours: '12', max_rounds: '200' };

const wholeWithin = (value: number, most: number) => Number.isInteger(value) && value >= 1 && value <= most;

/** 不合範圍就是 null，開始鍵停用（空白的數字是 0）；範圍和後端 `AwayPermitOpenRequest` 一樣，後端會再驗。 */
export function readForm(form: AwayPermitForm, maximumUsd: number): AwayPermitOpenRequest | null {
  const [usd, hours, rounds] = [form.max_total_usd, form.hours, form.max_rounds].map(Number);
  const valid = form.goal.trim() !== ''
    && usd > 0 && usd <= maximumUsd
    && wholeWithin(hours, 168)
    && wholeWithin(rounds, 1000);
  return valid ? { goal: form.goal, max_total_usd: usd, hours, max_rounds: rounds } : null;
}
