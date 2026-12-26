import type { ReactNode } from "react";
import { useTranslation } from "react-i18next";
import type { ShownWorkspace } from "@/hooks/settings/useLocalWorkspace";
import { workspaceLines } from "./local_workspace_words";

/** 送到小幫手的那一份工作區設定做到哪裡（ADR-0383）；``children`` 是那一頁自己要接著說的。 */
export function LocalWorkspaceStatus({ progress, children }: { progress: ShownWorkspace | null; children?: ReactNode }) {
    const { t } = useTranslation();
    const lines = progress ? workspaceLines(t, progress) : [];
    // 一直都在，裡面的字變了讀螢幕的軟體才會念；對話框關掉前外面會被藏起來，只有明寫 aria-live 的不會
    return (
        <div role="status" aria-live="polite" className="space-y-1 text-sm text-foreground">
            {lines.map((line) => <p key={line} className="break-words">{line}</p>)}
            {children}
        </div>
    );
}
