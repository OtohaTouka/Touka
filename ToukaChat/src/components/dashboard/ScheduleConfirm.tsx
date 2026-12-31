"use client";

import { useTranslation } from "react-i18next";
import type { Schedule } from "@/hooks/useHeartbeatSchedules";
import { heartbeatMode, wakesAtHome } from "@/lib/heartbeat_mode";
import { scheduleWhen } from "@/lib/schedule_when";

/** 不認得、或在別處改過的排程不會跑（ADR-0398）：先看每一個的內容，再一次都記到自己名下。 */
export function ScheduleConfirm({ schedules, disabled, onConfirm }: {
    schedules: Schedule[]; disabled: boolean; onConfirm: (ids: string[]) => void;
}) {
    const { t } = useTranslation();
    const waiting = schedules.filter(s => s.needs_confirm);
    if (waiting.length === 0) return null;
    const count = waiting.length;
    const title = t("dashboard.heartbeat_scheduler.confirm_title", { count });

    return (
        <section aria-label={title} className="space-y-3 rounded-2xl border border-status-warning/40 p-4">
            <h4 className="text-sm font-bold text-status-warning">{title}</h4>
            <p className="text-xs text-muted-foreground">{t("dashboard.heartbeat_scheduler.confirm_hint")}</p>
            <ul className="space-y-2">
                {waiting.map(s => (
                    <li key={s.id} className="space-y-1 rounded-xl bg-background p-3 text-xs">
                        <p className="flex flex-wrap gap-x-3 break-all font-bold">
                            <span>{s.agent_id}</span><span>{scheduleWhen(t, s)}</span><span>{heartbeatMode(s.security_level)}</span>
                            <span>{wakesAtHome(s) ? "Home" : `Pulse ${s.session_id}`}</span>
                        </p>
                        <p className="whitespace-pre-wrap break-words text-muted-foreground">{s.init_prompt}</p>
                    </li>
                ))}
            </ul>
            <button
                disabled={disabled}
                onClick={() => onConfirm(waiting.map(s => s.id))}
                className="rounded-xl bg-primary-button px-4 py-2 text-xs font-bold text-primary-foreground disabled:opacity-50"
            >
                {t("dashboard.heartbeat_scheduler.confirm_button", { count })}
            </button>
        </section>
    );
}
