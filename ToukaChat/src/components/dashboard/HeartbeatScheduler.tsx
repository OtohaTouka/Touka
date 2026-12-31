// src/components/dashboard/HeartbeatScheduler.tsx
"use client";

import { useState } from "react";
import { AlertTriangle, Clock, Plus, X } from "lucide-react";
import { useTranslation } from "react-i18next";
import { useAuth } from "@/contexts/AuthContext";
import { useConfirmToast } from "@/hooks/useConfirmToast";
import { useHeartbeatSchedules, type Schedule } from "@/hooks/useHeartbeatSchedules";
import { useAgents } from "@/lib/providers/AgentProvider";
import { cn } from "@/lib/utils";
import { ScheduleConfirm } from "./ScheduleConfirm";
import { ScheduleForm } from "./ScheduleForm";
import { ScheduleList } from "./ScheduleList";

/** 打開著的那張表單；`schedule` 是在編輯哪一筆，沒有就是新增。每打開一次換一個號碼。 */
type OpenForm = { number: number; schedule?: Schedule };

/** 排程頁的外框：表單在 `ScheduleForm`，要確認的在 `ScheduleConfirm`，卡片在 `ScheduleList`。 */
export function HeartbeatScheduler() {
    const { t } = useTranslation();
    const { agents: allAgents } = useAgents();
    const { user } = useAuth();
    const agents = allAgents.filter(agent => user?.role === "admin" || user?.owned_agents?.includes(agent.id));
    const { schedules, isLoading, isSaving, loadError, mutationError, loadSchedules, saveSchedule, deleteSchedule, confirmSchedules } = useHeartbeatSchedules();
    const { confirmToast } = useConfirmToast();
    const [form, setForm] = useState<OpenForm | null>(null);
    const editing = form?.schedule;

    const openForm = (schedule?: Schedule) => setForm(open => ({ number: (open?.number ?? 0) + 1, schedule }));

    const handleSave = async (payload: Partial<Schedule>) => {
        const saved = await saveSchedule(editing?.id ?? null, payload);
        // 存檔途中可能已經取消、又打開另一張：只關這一張
        if (saved) setForm(open => open === form ? null : open);
    };

    const handleEdit = (schedule: Schedule) => {
        openForm(schedule);
        window.scrollTo({ top: 0, behavior: 'smooth' });
    };

    const handleDelete = (id: string) => {
        confirmToast(t("dashboard.heartbeat_scheduler.confirm_delete_message"), () => deleteSchedule(id), t("dashboard.heartbeat_scheduler.confirm_delete_title"));
    };

    return (
        <div className="space-y-6 rounded-3xl border border-border bg-sidebar p-4 sm:p-8 shadow-xl">
            <div className="flex items-center justify-between">
                <h3 className="text-lg font-black text-foreground uppercase tracking-tight italic flex items-center gap-2">
                    <Clock className="w-5 h-5 text-primary" /> {t("dashboard.heartbeat_scheduler.title")}
                </h3>
                <button
                    onClick={() => form ? setForm(null) : openForm()}
                    className={cn(
                        "shrink-0 flex items-center gap-2 px-4 py-2 rounded-xl text-xs font-black shadow-lg hover:scale-105 transition-transform",
                        editing ? "bg-status-warning text-white" : "bg-primary-button text-primary-foreground"
                    )}
                >
                    {editing ? <X className="w-4 h-4" /> : <Plus className="w-4 h-4" />}
                    {editing ? t("dashboard.heartbeat_scheduler.cancel_edit") : (form ? t("dashboard.heartbeat_scheduler.cancel") : t("dashboard.heartbeat_scheduler.add_task"))}
                </button>
            </div>

            {(loadError || mutationError) && (
                <div role="alert" className="rounded-xl border border-status-error p-4 text-status-error">
                    <p>{mutationError || loadError}</p>
                    <button onClick={() => void loadSchedules()} disabled={isLoading || isSaving}>
                        {t("dashboard.heartbeat_scheduler.reload")}
                    </button>
                </div>
            )}

            {form && (
                <ScheduleForm
                    key={form.number}
                    schedule={editing}
                    current={schedules.find(s => s.id === editing?.id)}
                    agents={agents}
                    disabled={isSaving || isLoading || !!loadError}
                    onSave={handleSave}
                />
            )}

            {/* 一按就全部記到自己名下：管理員這裡只列他是主人的靈魂（他建的也算），別人的留給主人；要接手就編輯再存 */}
            <ScheduleConfirm
                schedules={schedules.filter(s => user?.role !== "admin" || user.owned_agents?.includes(s.agent_id))}
                disabled={isSaving || isLoading || !!loadError}
                onConfirm={ids => void confirmSchedules(ids)}
            />
            <ScheduleList
                schedules={schedules}
                isLoading={isLoading}
                isSaving={isSaving}
                stale={!!loadError}
                onEdit={handleEdit}
                onToggle={s => void saveSchedule(s.id, { ...s, active: !s.active })}
                onDelete={handleDelete}
            />

            <div className="flex items-center gap-3 p-4 bg-status-warning/10 border border-status-warning/20 rounded-2xl mt-4">
                <AlertTriangle className="w-5 h-5 text-status-warning shrink-0" />
                <p className="text-xs font-bold uppercase leading-relaxed text-status-warning">
                    {t("dashboard.heartbeat_scheduler.footer_notice")}
                </p>
            </div>
        </div>
    );
}
