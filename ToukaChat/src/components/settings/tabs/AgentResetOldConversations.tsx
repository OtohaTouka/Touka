"use client";

import { useTranslation } from "react-i18next";
import { Checkbox } from "@/components/ui/checkbox";
import type { AgentResetResponse } from "@/lib/types";

/** 勾了才展開的說明：刪掉什麼、別人的也會、哪裡還有. */
const DETAILS = ["what", "shared", "backup"] as const;

interface AgentResetOldConversationsOptionProps {
    checked: boolean;
    onChange: (next: boolean) => void;
    disabled?: boolean;
}

/** 重置對話框裡的「連舊對話也清掉」（ADR-0388）：預設不勾（每次打開由父元件歸零）. */
export function AgentResetOldConversationsOption({ checked, onChange, disabled }: AgentResetOldConversationsOptionProps) {
    const { t } = useTranslation();
    return (
        <div className="space-y-2 rounded-xl border border-status-error/30 bg-status-error/5 p-2 text-xs">
            <label className="flex items-start gap-2 font-bold text-foreground">
                <Checkbox checked={checked} disabled={disabled} onCheckedChange={(state) => onChange(state === true)} />
                <span>{t("settings.agent_reset.old_conversations.option_label")}</span>
            </label>
            {checked && (
                <div className="space-y-1.5 text-muted-foreground">
                    {DETAILS.map((key) => (
                        <p key={key}>{t(`settings.agent_reset.old_conversations.${key}`)}</p>
                    ))}
                </div>
            )}
        </div>
    );
}

/** 舊對話庫清了沒有：只看回應；沒勾時伺服器不會把它列在清除結果裡. */
export function AgentResetOldConversationsResult({ stores }: Pick<AgentResetResponse, "stores">) {
    const { t } = useTranslation();
    const folder = stores?.find((store) => store.name === "legacy");
    const unfinished = !!folder && (folder.error !== "" || folder.remaining > 0);
    const gone = folder && (folder.purged > 0 ? "cleared" : "nothing"); // 現在沒有東西：這次那份備份裡也沒有
    const outcome = unfinished ? "unfinished" : (gone ?? "kept");
    return (
        <p className={unfinished ? "font-bold text-status-warning" : "text-muted-foreground"}>
            {t(`settings.agent_reset.old_conversations.${outcome}`)}
        </p>
    );
}
