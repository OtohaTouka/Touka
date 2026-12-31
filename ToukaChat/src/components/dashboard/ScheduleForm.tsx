"use client";

import React, { useCallback, useEffect, useState } from "react";
import { AlertTriangle, Calendar, Clock, Plus, Repeat, Timer, X } from "lucide-react";
import { useTranslation } from "react-i18next";
import type { Schedule } from "@/hooks/useHeartbeatSchedules";
import { getActiveProxyUrl, fetchTouka } from "@/lib/connections";
import { logSSOTError } from "@/lib/error_handler";
import { heartbeatMode, wakesAtHome } from "@/lib/heartbeat_mode";
import { useSessionList } from "@/lib/providers/SessionListProvider";
import { canonicalSoulId, isChannel } from "@/lib/session_tree";
import { epochToTaipeiInput, getSystemEpoch, taipeiInputToEpoch } from "@/lib/time_utils";
import { cn } from "@/lib/utils";
import { WeekdayPicker } from "./WeekdayPicker";

type Option = { id: string; name?: string };

const HOME = { session_mode: "home", session_id: "home" };
/** 沒指定對話（空的）在後端也是這一個。 */
const CHANNEL = { session_mode: "independent", session_id: "pulse_channel_default" };
const LABEL = "px-1 text-xs font-black uppercase text-muted-foreground";
const BOX = "w-full bg-sidebar border border-input rounded-xl px-4 py-2 text-sm focus:ring-2 ring-primary/50 outline-none";

function Field({ label, children }: { label: string; children: React.ReactNode }) {
    return <label className="flex flex-col gap-2"><span className={LABEL}>{label}</span>{children}</label>;
}

/** 下拉選單。現在的值不在選項裡（靈魂刪了、對話或模型沒有了）就照原樣列出來，不能默默變成第一個。 */
function Choice({ label, value, options, unlisted, onChange }: {
    label: string; value: string; options: Option[]; unlisted?: string; onChange: (value: string) => void;
}) {
    const all = options.some(option => option.id === value) ? options : [...options, { id: value, name: unlisted }];
    return (
        <Field label={label}>
            <select value={value} onChange={e => onChange(e.target.value)} className={BOX}>
                {all.map(option => <option key={option.id} value={option.id}>{option.name || option.id}</option>)}
            </select>
        </Field>
    );
}

/** 不是排程的內容：開關存的時候看清單上的，其他三個是 Touka 自己記的。 */
const NOT_CONTENT = ["active", "made_by", "needs_confirm", "stopped_reason"];
/** 打開之後，清單上的那筆內容改過了。 */
const changedSince = (opened: Schedule, now: Schedule) => Object.keys({ ...opened, ...now })
    .some(key => !NOT_CONTENT.includes(key) && JSON.stringify(opened[key] ?? null) !== JSON.stringify(now[key] ?? null));

/** 新增或編輯一筆排程。每一格從打開時的那筆（或預設值）開始，換一筆時由外面給新的 `key` 重新掛載。 */
export function ScheduleForm({ schedule, current, agents, disabled, onSave }: {
    /** 打開時的那筆；沒有就是新增。 */
    schedule?: Schedule;
    /** 清單上現在的那筆：開關看它的；編輯途中被刪掉就沒有。 */
    current?: Schedule;
    agents: Option[];
    disabled: boolean;
    onSave: (payload: Partial<Schedule>) => void;
}) {
    const { t } = useTranslation();
    const { sessions } = useSessionList();
    const [mode, setMode] = useState(schedule?.mode ?? "interval");
    const [pickedAgent, setPickedAgent] = useState(schedule?.agent_id ?? "");
    const [minutes, setMinutes] = useState(String(schedule?.interval_minutes || 60));
    const [weekdays, setWeekdays] = useState([...new Set(schedule?.weekdays)]); // API 存得進重複的，會被數成七天全選
    const [dailyTimes, setDailyTimes] = useState(schedule?.daily_times ?? []);
    const [newDailyTime, setNewDailyTime] = useState("08:00");
    const [dailyTimePicked, setDailyTimePicked] = useState(false);
    const [onceDatetime, setOnceDatetime] = useState(epochToTaipeiInput(schedule?.once_datetime));
    const [pulseCount, setPulseCount] = useState(schedule?.pulse_count || 1);
    const [pulseSlots, setPulseSlots] = useState(schedule?.pulse_slots ?? null);
    const [securityLevel, setSecurityLevel] = useState(schedule?.security_level ?? "safe");
    const [target, setTarget] = useState(schedule ? { session_mode: schedule.session_mode, session_id: schedule.session_id } : HOME);
    const [initPrompt, setInitPrompt] = useState(
        schedule ? schedule.init_prompt ?? "" : t("dashboard.heartbeat_scheduler.default_init_prompt"));
    const [modelOverride, setModelOverride] = useState(schedule?.model_override ?? "");
    const [models, setModels] = useState<Option[]>([]);

    const agentId = pickedAgent || (agents[0]?.id ?? "");
    const atHome = wakesAtHome(target);
    // 叫得醒的對話：這個靈魂的，不是無痕、舊家（只能看）或內部頻道
    const talks = sessions.filter(s => s.agent_id && canonicalSoulId(s.agent_id) === canonicalSoulId(agentId)
        && !s.incognito && !s.is_old_home && !isChannel(s.id));
    const timesWithNew = newDailyTime && !dailyTimes.includes(newDailyTime) ? [...dailyTimes, newDailyTime].sort() : dailyTimes;
    // 挑了時間還沒按加就送出，幫他加；沒動過的那一格只是預設的 08:00，不算
    const dailyTimesToSave = dailyTimePicked ? timesWithNew : dailyTimes;
    const onceAt = taipeiInputToEpoch(onceDatetime);
    const active = current?.active ?? true;

    const say = (key: string, field?: string) => t(`dashboard.heartbeat_scheduler.${key}`, { field });
    /** 不能存的原因，沒有就是 null。停用的不會跑，時間過了也照樣能存（和 Heartbeat 一樣）。 */
    const problem = (() => {
        if (schedule && !current) return say("problem_deleted");
        if (mode === "interval" && !(Number.isInteger(Number(minutes)) && Number(minutes) >= 1)) return say("problem_number", say("label_interval_minutes"));
        if (mode === "daily" && dailyTimesToSave.length === 0) return say("problem_no_time");
        if (mode === "once") {
            if (onceAt === null) return say("problem_once_empty");
            if (Number.isNaN(onceAt)) return say("problem_once_year"); // 格子裡有值卻不是時間：年份超過四位數
            if (active && onceAt <= getSystemEpoch()) return say("problem_once_past");
        }
        if (pulseCount < 1) return say("problem_number", say("label_pulse_count"));
        if (pulseSlots !== null && pulseSlots < 0) return say("problem_number", say("label_react_slots"));
        return null;
    })();
    const overwrites = schedule && current && changedSince(schedule, current) ? say("overwrites_newer") : null;

    const submit = () => onSave({
        id: schedule?.id,
        agent_id: agentId,
        mode,
        pulse_count: pulseCount,
        pulse_slots: pulseSlots,
        security_level: securityLevel,
        init_prompt: initPrompt,
        active,
        ...target,
        model_override: modelOverride || null,
        // 存檔是合併：不是每日的也要明確清空，不然會留著舊的。七天全選就是每天
        weekdays: mode === "daily" && weekdays.length < 7 ? weekdays : [],
        ...(mode === "interval" && { interval_minutes: Number(minutes) }),
        ...(mode === "daily" && { daily_times: dailyTimesToSave }),
        ...(mode === "once" && { once_datetime: onceAt }),
    });

    const fetchModels = useCallback(async () => {
        try {
            const res = await fetchTouka(getActiveProxyUrl(), "/v1/models");
            if (res.ok) setModels((await res.json()).data || []);
        } catch (e) {
            logSSOTError(e, "ScheduleForm:fetchModels");
        }
    }, []);

    useEffect(() => {
        // eslint-disable-next-line react-hooks/set-state-in-effect -- 掛載時載入模型清單（非同步 setState 屬預期）
        fetchModels();
    }, [fetchModels]);

    return (
        <div className={cn(
            "p-4 sm:p-6 bg-background rounded-3xl border-2 space-y-6 animate-in slide-in-from-top duration-300",
            schedule ? "border-status-warning/20 shadow-status-warning/5 shadow-2xl" : "border-primary/20"
        )}>
            <div className="flex items-center gap-2 mb-2 px-1">
                <div className={cn("w-2 h-2 rounded-full animate-pulse", schedule ? "bg-status-warning" : "bg-primary")}></div>
                <span className={cn("text-xs font-black uppercase tracking-widest", schedule ? "text-status-warning" : "text-primary")}>
                    {schedule ? t("dashboard.heartbeat_scheduler.editing_schedule") : t("dashboard.heartbeat_scheduler.creating_schedule")}
                </span>
            </div>
            {/* Mode Selection */}
            <div className="flex bg-sidebar p-1 rounded-2xl border border-border">
                {([
                    { id: "interval", label: t("dashboard.heartbeat_scheduler.mode_interval"), icon: <Timer className="w-3 h-3" /> },
                    { id: "daily", label: t("dashboard.heartbeat_scheduler.mode_daily"), icon: <Repeat className="w-3 h-3" /> },
                    { id: "once", label: t("dashboard.heartbeat_scheduler.mode_once"), icon: <Calendar className="w-3 h-3" /> }
                ] as const).map(m => (
                    <button
                        key={m.id}
                        aria-pressed={mode === m.id}
                        onClick={() => setMode(m.id)}
                        className={cn(
                            "flex-1 flex items-center justify-center gap-2 py-2 rounded-xl text-xs font-black uppercase transition-all",
                            mode === m.id ? "bg-primary-button text-primary-foreground shadow-md" : "text-muted-foreground hover:text-primary"
                        )}
                    >
                        {m.icon} {m.label}
                    </button>
                ))}
            </div>

            <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                <Choice
                    label={t("dashboard.heartbeat_scheduler.label_target_agent")}
                    value={agentId}
                    options={agents}
                    onChange={id => {
                        setPickedAgent(id);
                        if (!atHome) setTarget(CHANNEL); // 指定的那段是上一個靈魂的
                    }}
                />

                {mode === "interval" && (
                    <Field label={t("dashboard.heartbeat_scheduler.label_interval_minutes")}>
                        <input type="number" min="1" value={minutes} onChange={e => setMinutes(e.target.value)} className={BOX} />
                    </Field>
                )}

                {mode === "daily" && (
                    <div className="sm:col-span-2 space-y-4 p-4 bg-sidebar/50 rounded-2xl border border-dashed border-border/50">
                        <WeekdayPicker value={weekdays} onChange={setWeekdays} />
                        <div className="space-y-2">
                            <label htmlFor="daily-time-input" className={LABEL}>{t("dashboard.heartbeat_scheduler.label_add_time")}</label>
                            <div className="flex gap-2">
                                <input
                                    id="daily-time-input"
                                    type="time"
                                    value={newDailyTime}
                                    onChange={e => { setNewDailyTime(e.target.value); setDailyTimePicked(true); }}
                                    className={BOX}
                                />
                                <button
                                    onClick={() => { setDailyTimes(timesWithNew); setDailyTimePicked(false); }}
                                    aria-label="plus"
                                    className="p-2 bg-primary-button text-white rounded-xl hover:bg-primary/80 transition-colors shadow-lg shadow-primary/20"
                                >
                                    <Plus className="w-4 h-4" />
                                </button>
                            </div>
                        </div>

                        {dailyTimes.length > 0 && (
                            <div className="space-y-2">
                                <p className={LABEL}>{t("dashboard.heartbeat_scheduler.label_configured_times")}</p>
                                <div className="flex flex-wrap gap-2">
                                    {dailyTimes.map(time => (
                                        <div key={time} className="flex items-center gap-2 px-3 py-1.5 bg-primary/10 border border-primary/20 rounded-lg text-xs font-bold text-primary animate-in zoom-in duration-200">
                                            <Clock className="w-3 h-3" />
                                            {time}
                                            <button
                                                onClick={() => setDailyTimes(dailyTimes.filter(item => item !== time))}
                                                aria-label={`remove ${time}`}
                                                className="p-0.5 hover:bg-primary/20 rounded transition-colors"
                                            >
                                                <X className="w-3 h-3" />
                                            </button>
                                        </div>
                                    ))}
                                </div>
                            </div>
                        )}
                    </div>
                )}

                {mode === "once" && (
                    <Field label={t("dashboard.heartbeat_scheduler.label_execution_time")}>
                        <input type="datetime-local" value={onceDatetime} onChange={e => setOnceDatetime(e.target.value)} className={BOX} />
                    </Field>
                )}
            </div>

            <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                <Choice
                    label={t("dashboard.heartbeat_scheduler.label_session_mode")}
                    value={atHome ? "home" : "independent"}
                    options={[
                        { id: "home", name: t("dashboard.heartbeat_scheduler.session_mode_home") },
                        { id: "independent", name: t("dashboard.heartbeat_scheduler.session_mode_independent") },
                    ]}
                    onChange={id => setTarget(id === "home" ? HOME : CHANNEL)}
                />
                <Choice
                    label={t("dashboard.heartbeat_scheduler.label_model_override")}
                    value={modelOverride}
                    options={[{ id: "", name: t("dashboard.heartbeat_scheduler.model_override_default") }, ...models]}
                    onChange={setModelOverride}
                />
            </div>

            <div className="grid grid-cols-1 sm:grid-cols-3 gap-4">
                <Choice
                    label={t("dashboard.heartbeat_scheduler.label_security_level")}
                    value={securityLevel}
                    options={[
                        { id: "safe", name: t("dashboard.heartbeat_scheduler.security_safe") },
                        { id: "full", name: t("dashboard.heartbeat_scheduler.security_full") },
                    ]}
                    unlisted={heartbeatMode(securityLevel)}
                    onChange={setSecurityLevel}
                />
                <Field label={t("dashboard.heartbeat_scheduler.label_pulse_count")}>
                    <input type="number" min="1" value={pulseCount} onChange={e => setPulseCount(parseInt(e.target.value) || 1)} className={BOX} />
                </Field>
                <Field label={t("dashboard.heartbeat_scheduler.label_react_slots")}>
                    <input
                        type="number"
                        min="1"
                        placeholder={t("dashboard.heartbeat_scheduler.placeholder_follow_global_budget")}
                        value={pulseSlots || ""}
                        onChange={e => setPulseSlots(e.target.value === "" ? null : parseInt(e.target.value))}
                        className={BOX}
                    />
                    {pulseSlots === null && (
                        <span className="text-xs text-primary/60 px-1 font-bold italic">
                            {t("dashboard.heartbeat_scheduler.budget_hint")}
                        </span>
                    )}
                </Field>
            </div>

            {!atHome && (
                <Choice
                    label={t("dashboard.heartbeat_scheduler.label_select_session")}
                    value={target.session_id || CHANNEL.session_id}
                    options={[
                        { id: CHANNEL.session_id, name: t("dashboard.heartbeat_scheduler.default_pulse_channel") },
                        ...talks.map(s => ({ id: s.id, name: `${s.title} (${s.id.slice(0, 8)}...)` })),
                    ]}
                    onChange={id => {
                        setTarget({ ...CHANNEL, session_id: id });
                        setPickedAgent(agentId); // 對話是這個靈魂的：清單順序變了也不能換成別的靈魂
                    }}
                />
            )}

            <Field label={t("dashboard.heartbeat_scheduler.label_init_prompt")}>
                <textarea value={initPrompt} onChange={e => setInitPrompt(e.target.value)} className={cn(BOX, "h-20 resize-none")} />
            </Field>

            {[problem, overwrites].map(text => text && (
                <p key={text} role="status" className="flex items-start gap-2 px-1 text-sm font-bold text-foreground">
                    <AlertTriangle className="mt-0.5 w-4 h-4 shrink-0 text-status-warning" />{text}
                </p>
            ))}
            <button
                onClick={submit}
                disabled={disabled || !agentId || !!problem}
                className={cn(
                    "w-full py-3 rounded-2xl font-black text-sm shadow-xl disabled:opacity-50 disabled:grayscale transition-all",
                    schedule ? "bg-status-warning text-white shadow-status-warning/20" : "bg-primary-button text-primary-foreground shadow-primary/20"
                )}
            >
                {schedule ? t("dashboard.heartbeat_scheduler.submit_edit") : t("dashboard.heartbeat_scheduler.submit_create")}
            </button>
        </div>
    );
}
