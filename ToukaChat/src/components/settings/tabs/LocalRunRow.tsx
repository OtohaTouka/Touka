import type { ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { useAgents } from "@/lib/providers/AgentProvider";
import { useSessionList } from "@/lib/providers/SessionListProvider";
import type { LocalRunEndedView, LocalRunView } from "@/lib/types";
import { showWords } from "@/lib/visible_text";

const PREFIX = "settings.local_helper_tab.runs.";

interface LocalRunRowProps {
    row: LocalRunView | LocalRunEndedView;
    /** 跑了多久，或怎麼結束的。 */
    state: string;
    children?: ReactNode;
}

/** 一個程式：指令、哪個靈魂、哪段對話、在哪個資料夾、誰放行的。名字是小幫手給的，一律當純文字。 */
export function LocalRunRow({ row, state, children }: LocalRunRowProps) {
    const { t } = useTranslation();
    const { agents } = useAgents();
    const { sessions } = useSessionList();
    const about = {
        soul: agents.find((agent) => agent.id === row.soul)?.name ?? row.soul,
        // Touka 重開過就不知道是哪段對話，用小幫手開始時看到的標題
        title: sessions.find((session) => session.id === row.session_id)?.title || row.conversation,
        folder: row.subfolder ? `${row.folder}\\${row.subfolder}` : row.folder,
    };
    // 誰放行的自己一行：不和小幫手給的名字混在一起
    const by = t(`${PREFIX}by.${row.decided_by}`);
    return (
        <li className="bg-background border border-input rounded-xl py-2.5 px-4 space-y-1">
            <p className="max-h-24 overflow-y-auto whitespace-pre-wrap break-all font-mono text-xs text-foreground">
                {showWords(row.command)}
            </p>
            <p className="text-xs text-muted-foreground break-words">{showWords(t(`${PREFIX}about`, about))}</p>
            <p className="text-xs text-muted-foreground">{t(`${PREFIX}state`, { by, state })}</p>
            {children}
        </li>
    );
}
