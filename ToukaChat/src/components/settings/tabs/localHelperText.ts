import type { TFunction } from "i18next";

const UNITS = "settings.local_helper_tab.units.";
const MINUTE = 60;
const HOUR = 60 * MINUTE;
const DAY = 24 * HOUR;

/** 一段時間，最多兩個單位，和小幫手的說法一樣；剩多久用 ``Math.ceil``，跑了多久用 ``Math.floor``。 */
export function durationText(t: TFunction, seconds: number, round: (value: number) => number): string {
    const step = seconds >= DAY ? HOUR : MINUTE;
    const whole = round(seconds / step) * step;
    if (whole === 0) return t(`${UNITS}seconds`, { n: seconds });
    const parts =
        whole >= DAY
            ? { days: whole / DAY, hours: (whole % DAY) / HOUR }
            : { hours: whole / HOUR, minutes: (whole % HOUR) / MINUTE };
    return Object.entries(parts)
        .map(([unit, amount]) => ({ unit, n: Math.floor(amount) }))
        .filter(({ n }) => n > 0)
        .map(({ unit, n }) => t(`${UNITS}${unit}`, { n }))
        .join(" ");
}
