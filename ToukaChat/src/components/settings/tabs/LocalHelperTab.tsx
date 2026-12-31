import { Fragment, useCallback, useState } from "react";
import { useTranslation } from "react-i18next";
import { HardDrive } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { useLocalHelper } from "@/hooks/settings/useLocalHelper";
import { useLocalHelperFolders } from "@/hooks/settings/useLocalHelperFolders";
import { useLocalWorkspace } from "@/hooks/settings/useLocalWorkspace";
import { logSSOTError } from "@/lib/error_handler";
import { useRefreshProjects } from "@/lib/providers/ProjectProvider";
import { LocalHelperFolders } from "./LocalHelperFolders";
import { LocalHelperOpenFolder } from "./LocalHelperOpenFolder";
import { LocalLeasePanel } from "./LocalLeasePanel";
import { LocalRunsPanel } from "./LocalRunsPanel";
import { LocalWorkspaceAdd } from "./LocalWorkspaceDialog";
import { LocalWorkspaceStatus } from "./LocalWorkspaceStatus";

type PendingAction = "rotate" | "revoke" | null;

// 小幫手的輪詢因為版本不符被拒時，說要更新哪一邊（ADR-0330）
const VERSION_PROBLEM_MESSAGES = {
    helper_older: "settings.local_helper_tab.status_helper_older",
    touka_older: "settings.local_helper_tab.status_touka_older",
} as const;

/**
 * 本機小幫手的配對（ADR-0312）、租約與在跑的程式（ADR-0353）、開放中的資料夾（ADR-0330），
 * 以及新增工作區（ADR-0384；0.18.0 以前的小幫手是請它開放資料夾，ADR-0320），各由自己的元件負責。
 * 核准都在小幫手自己的視窗。
 */
export function LocalHelperTab() {
    const { t } = useTranslation();
    const { status, failed, code, busy, createPairing, revokePairing } = useLocalHelper();
    const [pending, setPending] = useState<PendingAction>(null);
    const [refresh, setRefresh] = useState(0);
    const refreshProjects = useRefreshProjects();
    // 拿掉資料夾，用它的專案也會少一個
    const reread = useCallback(() => { setRefresh((value) => value + 1); void refreshProjects?.(); }, [refreshProjects]);
    const connected = status !== null && status.paired && status.online;
    const folders = useLocalHelperFolders(status?.paired === true, refresh);
    const work = useLocalWorkspace(folders, reread);
    // 「裝好之後」的第二步：開放好、也選了靈魂（或有專案在用）才算做完
    const programFolder =
        connected &&
        folders.kind === "loaded" &&
        (folders.data.folders ?? []).some(
            (folder) => folder.executable && folder.usable && (folder.souls.length > 0 || !!folder.projects?.length),
        );

    const run = async (action: () => Promise<boolean>) => {
        setPending(null);
        if (await action()) reread(); // 換成自己配對之後，之前說過「不是你」的名單要重讀
        else toast.error(t("settings.local_helper_tab.action_failed"));
    };

    const copyCode = async () => {
        if (!code) return;
        try {
            await navigator.clipboard.writeText(code);
            toast.success(t("settings.local_helper_tab.copied"));
        } catch (err) {
            logSSOTError(err, "LocalHelperTab:copy");
            toast.error(t("settings.local_helper_tab.action_failed"));
        }
    };

    const statusText = () => {
        if (failed) return t("settings.local_helper_tab.load_failed");
        if (!status) return "";
        if (!status.paired) return t("settings.local_helper_tab.status_unpaired");
        if (!status.online && status.version_problem) return t(VERSION_PROBLEM_MESSAGES[status.version_problem]);
        if (!status.online) return t("settings.local_helper_tab.status_offline");
        return t("settings.local_helper_tab.status_online", { version: status.helper_version ?? "" });
    };

    return (
        <section className="space-y-4">
            <h4 className="text-sm font-bold text-foreground flex items-center gap-2">
                <HardDrive className="w-4 h-4 text-primary" /> {t("settings.local_helper_tab.heading")}
            </h4>
            <p className="text-sm text-muted-foreground">{t("settings.local_helper_tab.intro")}</p>

            {failed && !status ? (
                <p className="text-sm text-destructive">{t("settings.local_helper_tab.load_failed")}</p>
            ) : (
                status && (
                    <div className="bg-muted/20 border border-border rounded-3xl p-6 space-y-4">
                        <p className="text-sm text-foreground">{statusText()}</p>
                        {!status.paired && <p className="text-xs text-muted-foreground">{t("settings.local_helper_tab.install_help")}</p>}

                        {code && (
                            <div className="space-y-2">
                                <p className="text-sm font-bold text-foreground">{t("settings.local_helper_tab.code_title")}</p>
                                <code className="block break-all text-sm bg-background border border-input rounded-xl py-2.5 px-4">{code}</code>
                                <p className="text-xs text-muted-foreground">{t("settings.local_helper_tab.code_help")}</p>
                                <Button variant="outline" size="sm" onClick={() => void copyCode()}>
                                    {t("settings.local_helper_tab.copy")}
                                </Button>
                            </div>
                        )}

                        {pending ? (
                            <div className="space-y-2">
                                <p className="text-sm text-foreground">
                                    {t(pending === "rotate" ? "settings.local_helper_tab.rotate_confirm" : "settings.local_helper_tab.revoke_confirm")}
                                </p>
                                <div className="flex gap-2">
                                    <Button
                                        size="sm"
                                        disabled={busy}
                                        onClick={() => void run(pending === "rotate" ? createPairing : revokePairing)}
                                    >
                                        {t("settings.local_helper_tab.confirm")}
                                    </Button>
                                    <Button variant="outline" size="sm" onClick={() => setPending(null)}>
                                        {t("settings.local_helper_tab.cancel")}
                                    </Button>
                                </div>
                            </div>
                        ) : (
                            <div className="flex gap-2">
                                {status.paired ? (
                                    <>
                                        <Button size="sm" disabled={busy} onClick={() => setPending("rotate")}>
                                            {t("settings.local_helper_tab.rotate")}
                                        </Button>
                                        <Button variant="outline" size="sm" disabled={busy} onClick={() => setPending("revoke")}>
                                            {t("settings.local_helper_tab.revoke")}
                                        </Button>
                                    </>
                                ) : (
                                    <Button size="sm" disabled={busy} onClick={() => void run(createPairing)}>
                                        {t("settings.local_helper_tab.pair")}
                                    </Button>
                                )}
                            </div>
                        )}

                        {/* 沒連上時也留著：程式可能還在跑，它們會說看不到。換了配對碼就重新讀 */}
                        {status.paired && (!status.online || status.runs_programs) && (
                            <Fragment key={code}>
                                <LocalLeasePanel programFolder={programFolder} told={work.progress?.lease} />
                                <LocalRunsPanel />
                            </Fragment>
                        )}
                        {connected && !status.runs_programs && (
                            <p className="text-sm text-muted-foreground">{t("settings.local_helper_tab.cannot_run")}</p>
                        )}
                        <LocalHelperFolders key={`folders-${code}`} status={status} folders={folders} work={work} onChanged={reread} />
                        {status.paired && (
                            <div key={`workspace-${code}`} className="space-y-2">
                                <LocalWorkspaceAdd work={work} />
                                <LocalWorkspaceStatus progress={work.progress}>
                                    {(work.progress?.state === "asking" || work.progress?.state === "checking") && (
                                        <p>{t("settings.local_helper_tab.workspace.leave")}</p>
                                    )}
                                </LocalWorkspaceStatus>
                            </div>
                        )}
                        {work.available === false && <LocalHelperOpenFolder status={status} onOpened={reread} />}
                    </div>
                )
            )}
        </section>
    );
}
