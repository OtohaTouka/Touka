"use client";

import {
    AlertTriangle, Brain, Calendar, Edit2, Home, MessageSquare, Power, RefreshCw, Repeat, Shield, Timer, Trash2
} from "lucide-react";
import { useTranslation } from "react-i18next";
import type { Schedule } from "@/hooks/useHeartbeatSchedules";
import { heartbeatMode, wakesAtHome } from "@/lib/heartbeat_mode";
import { scheduleWhen } from "@/lib/schedule_when";
import { getSystemEpoch } from "@/lib/time_utils";
import { cn } from "@/lib/utils";

/** 排程卡片；`stale` 是清單沒讀到，只能看、不能改。 */
export function ScheduleList({ schedules, isLoading, isSaving, stale, onEdit, onToggle, onDelete }: {
    schedules: Schedule[]; isLoading: boolean; isSaving: boolean; stale: boolean;
    onEdit: (schedule: Schedule) => void; onToggle: (schedule: Schedule) => void; onDelete: (id: string) => void;
}) {
    const { t } = useTranslation();

    return (
        <>
            <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
                {schedules.map(s => {
                    // 時間過了就不會再到點：可能跑過、錯過，或正在等對話空下來，這裡分不出來
                    const passed = s.mode === "once" && !!s.once_datetime && s.once_datetime <= getSystemEpoch();
                    const live = s.active && !passed && !s.needs_confirm && !s.stopped_reason;
                    const notes = [s.made_by && `made_by_${s.made_by}`, s.needs_confirm && "needs_confirm", s.stopped_reason && `stopped_${s.stopped_reason}`];
                    return (
                        <div key={s.id} className={cn(
                            "p-5 rounded-3xl border transition-all relative overflow-hidden flex flex-col justify-between h-full",
                            live ? "bg-background border-primary/20 shadow-md" : "bg-background/50 border-border",
                            !live && !s.needs_confirm && !s.stopped_reason && s.made_by !== "other" && "opacity-60" // 有話要他讀的不變淡
                        )}>
                            {live && <div className="absolute top-0 right-0 w-20 h-20 bg-primary/5 blur-3xl rounded-full -mr-10 -mt-10 animate-pulse"></div>}

                            <div>
                                <div className="flex justify-between items-start mb-4">
                                    <div className="flex min-w-0 items-center gap-3">
                                        <div className={cn("p-2 rounded-xl", live ? "bg-primary/10 text-primary" : "bg-muted text-muted-foreground")}>
                                            {s.mode === "daily" ? <Repeat className="w-5 h-5" /> : s.mode === "once" ? <Calendar className="w-5 h-5" /> : <Timer className="w-5 h-5" />}
                                        </div>
                                        <div className="min-w-0">
                                            <h4 className="font-black text-sm text-foreground uppercase tracking-tight italic break-words">Agent: {s.agent_id}</h4>
                                            <div className="text-xs font-bold text-muted-foreground uppercase">{scheduleWhen(t, s)}</div>
                                        </div>
                                    </div>
                                    <div className="flex shrink-0 gap-2">
                                        <button aria-label={t("dashboard.heartbeat_scheduler.edit_schedule")} disabled={isSaving} onClick={() => onEdit(s)} className="p-2 hover:bg-sidebar rounded-lg transition-colors text-muted-foreground hover:text-status-warning">
                                            <Edit2 className="w-4 h-4" />
                                        </button>
                                        <button aria-label={t(`dashboard.heartbeat_scheduler.${s.active ? "turn_off" : "turn_on"}`)} disabled={isSaving || stale} onClick={() => onToggle(s)} className="p-2 hover:bg-sidebar rounded-lg transition-colors text-muted-foreground hover:text-primary">
                                            <Power className={cn("w-4 h-4", s.active && "text-primary")} />
                                        </button>
                                        <button aria-label={t("dashboard.heartbeat_scheduler.delete_schedule")} disabled={isSaving || stale} onClick={() => onDelete(s.id)} className="p-2 hover:bg-sidebar rounded-lg transition-colors text-muted-foreground hover:text-status-error">
                                            <Trash2 className="w-4 h-4" />
                                        </button>
                                    </div>
                                </div>

                                <div className="space-y-4">
                                    <div className="flex flex-wrap items-center gap-3 text-xs">
                                        <div className="flex items-center gap-1 font-black uppercase tracking-widest text-muted-foreground">
                                            <Home className={cn("w-3 h-3", wakesAtHome(s) ? "text-status-warning" : "text-muted-foreground")} />
                                            <span>{wakesAtHome(s) ? "Home" : "Pulse"}</span>
                                        </div>
                                        <div className="flex items-center gap-1 font-black uppercase tracking-widest text-muted-foreground">
                                            <Shield className="w-3 h-3" /> <span className={heartbeatMode(s.security_level) === "YOLO" ? "text-status-warning" : "text-status-success"}>{heartbeatMode(s.security_level)}</span>
                                        </div>
                                        <div className="flex items-center gap-1 font-black uppercase tracking-widest text-muted-foreground">
                                            <Brain className="w-3 h-3" /> <span className="text-primary">{s.model_override ? s.model_override.slice(0, 15) + "..." : "SSOT"}</span>
                                        </div>
                                        <div className="flex items-center gap-1 font-black uppercase tracking-widest text-muted-foreground">
                                            <RefreshCw className="w-3 h-3" /> Pulses: {s.pulse_count || 1} | Slots: {s.pulse_slots}
                                        </div>
                                    </div>

                                    {/* 別人排的、停用中的：打開就用自己的身分跑，先看得到整段 */}
                                    <div className={cn("p-3 bg-sidebar rounded-2xl border border-border/50 text-xs text-muted-foreground italic break-words", (s.active || s.made_by !== "other") && "line-clamp-2")}>
                                        <MessageSquare className="w-3 h-3 inline mr-1 opacity-50" />
                                        {s.init_prompt || t("dashboard.heartbeat_scheduler.no_prompt")}
                                    </div>
                                    {notes.map(note => note && <p key={note} className="text-xs text-muted-foreground">{t(`dashboard.heartbeat_scheduler.${note}`)}</p>)}
                                </div>
                            </div>

                            {(passed || live) && (
                                <div className="text-right text-xs font-black text-muted-foreground uppercase tracking-widest mt-4 pt-2 border-t border-border/30">
                                    {passed ? t("dashboard.heartbeat_scheduler.once_passed") : <span className="text-primary animate-pulse">Monitoring...</span>}
                                </div>
                            )}
                        </div>
                    );
                })}

                {schedules.length === 0 && !isLoading && !stale && (
                    <div className="col-span-full py-20 bg-background/50 rounded-3xl border border-dashed border-border flex flex-col items-center justify-center gap-3 text-muted-foreground">
                        <AlertTriangle className="w-10 h-10 opacity-20" />
                        <p className="text-sm font-bold uppercase tracking-widest opacity-40 italic">{t("dashboard.heartbeat_scheduler.empty_state")}</p>
                    </div>
                )}
            </div>
            {schedules.length > 0 && <p className="px-1 text-xs text-muted-foreground">{t("dashboard.heartbeat_scheduler.runs_not_shown")}</p>}
        </>
    );
}
