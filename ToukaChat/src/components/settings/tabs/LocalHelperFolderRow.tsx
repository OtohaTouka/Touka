import type { ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { Button } from "@/components/ui/button";
import type { LocalFolderView, LocalRevokeRequest } from "@/lib/types";
import { isStopped } from "./local_folder_words";

const PREFIX = "settings.local_helper_tab.";

function networkWords({ network }: LocalFolderView): string {
    if (network == null) return "folders_network_unknown";
    return network ? "folders_online" : "folders_no_network";
}

interface LocalHelperFolderRowProps {
    folder: LocalFolderView;
    /** 小幫手被看見時不能在這裡改（ADR-0330）。 */
    canChange: boolean;
    disabled: boolean;
    onAsk: (change: LocalRevokeRequest["change"]) => void;
    /** 小幫手收、也還能放寬的才有（ADR-0384）。 */
    onWiden?: () => void;
    /** 按了按鈕之後要問的，和結果。 */
    below: ReactNode;
    /** 給哪些靈魂用（ADR-0376）。 */
    children: ReactNode;
}

/**
 * 開放名單的一列：名稱、權限、暫停中、完整路徑；可以改的才有「改成只能讀」，每一列都有「拿掉」
 * （ADR-0330 2b，按了就縮小）。可以跑程式的不能改成只能讀，但可以「關掉上網」（ADR-0383）；
 * 小幫手沒說能不能上網（`null`，多半是舊版）就寫看不到，也沒有那個按鈕。
 */
export function LocalHelperFolderRow({ folder, canChange, disabled, onAsk, onWiden, below, children }: LocalHelperFolderRowProps) {
    const { t } = useTranslation();
    const permission = folder.executable ? "folders_executable" : folder.writable ? "folders_writable" : "folders_read_only";
    const wider = isStopped(folder) ? "reopen" : "widen";
    return (
        <li className="bg-background border border-input rounded-xl py-2.5 px-4 space-y-1">
            <p className="text-sm text-foreground">
                <span className="font-bold">{folder.name}</span>{" "}
                <span className="text-muted-foreground">{t(`${PREFIX}${permission}`)}</span>
                {folder.executable && (
                    <span className="text-muted-foreground">{" · "}{t(`${PREFIX}${networkWords(folder)}`)}</span>
                )}
                {!folder.usable && <span className="text-destructive"> {t(`${PREFIX}folders_paused`)}</span>}
            </p>
            <p className="text-xs text-muted-foreground break-all select-all">{folder.path}</p>
            {children}
            {canChange && (
                <div className="flex flex-wrap gap-2">
                    {onWiden && (
                        <Button
                            variant="outline"
                            size="sm"
                            disabled={disabled}
                            aria-label={t(`${PREFIX}workspace.${wider}_label`, { name: folder.name })}
                            onClick={onWiden}
                        >
                            {t(`${PREFIX}workspace.${wider}`)}
                        </Button>
                    )}
                    {folder.writable && !folder.executable && (
                        <Button
                            variant="outline"
                            size="sm"
                            disabled={disabled}
                            aria-label={t(`${PREFIX}folders_make_read_only_label`, { name: folder.name })}
                            onClick={() => onAsk("read_only")}
                        >
                            {t(`${PREFIX}folders_make_read_only`)}
                        </Button>
                    )}
                    {folder.executable && folder.network && (
                        <Button
                            variant="outline"
                            size="sm"
                            disabled={disabled}
                            aria-label={t(`${PREFIX}folders_close_network_label`, { name: folder.name })}
                            onClick={() => onAsk("no_network")}
                        >
                            {t(`${PREFIX}folders_close_network`)}
                        </Button>
                    )}
                    <Button
                        variant="outline"
                        size="sm"
                        disabled={disabled}
                        aria-label={t(`${PREFIX}folders_remove_label`, { name: folder.name })}
                        onClick={() => onAsk("remove")}
                    >
                        {t(`${PREFIX}folders_remove`)}
                    </Button>
                </div>
            )}
            {below}
        </li>
    );
}
