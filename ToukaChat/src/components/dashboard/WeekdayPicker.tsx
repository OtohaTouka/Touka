"use client";

import { useTranslation } from "react-i18next";
import { cn } from "@/lib/utils";

/** 0＝週一，和後端一樣。 */
const WEEKDAYS = [0, 1, 2, 3, 4, 5, 6];

/** 選星期幾；都沒選就是每天。 */
export function WeekdayPicker({ value, onChange }: { value: number[]; onChange: (days: number[]) => void }) {
    const { t } = useTranslation();
    const label = t("dashboard.heartbeat_scheduler.label_weekdays");
    return (
        <div role="group" aria-label={label} className="space-y-2">
            <p className="px-1 text-xs font-black uppercase text-muted-foreground">{label}</p>
            <div className="flex flex-wrap gap-2">
                {WEEKDAYS.map(day => (
                    <button
                        key={day}
                        aria-pressed={value.includes(day)}
                        onClick={() => onChange(WEEKDAYS.filter(d => value.includes(d) !== (d === day)))}
                        className={cn(
                            "px-3 py-2 rounded-xl border text-xs font-bold transition-colors",
                            value.includes(day) ? "bg-primary-button border-transparent text-primary-foreground"
                                : "bg-sidebar border-input text-muted-foreground hover:text-primary"
                        )}
                    >
                        {t(`dashboard.env_settings.schedule_wd_${day}`)}
                    </button>
                ))}
            </div>
        </div>
    );
}
