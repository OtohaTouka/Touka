import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Button } from "@/components/ui/button";
import { useLocalFolderRevoke, type RevokeOutcome } from "@/hooks/settings/useLocalFolderRevoke";
import { useLocalFolderSouls } from "@/hooks/settings/useLocalFolderSouls";
import type { LocalHelperFolders as Folders } from "@/hooks/settings/useLocalHelperFolders";
import type { ErrorCode } from "@/lib/error_codes";
import type { LocalFolderPage, LocalFolderView, LocalHelperStatus, LocalRevokeRequest } from "@/lib/types";
import { LocalFolderSouls, LocalSoulsNotice } from "./LocalFolderSouls";
import { LocalHelperFolderRow } from "./LocalHelperFolderRow";
import { LocalRememberedFolders } from "./LocalRememberedFolders";

const PREFIX = "settings.local_helper_tab.";
const RESULT_PREFIX = `${PREFIX}revoke_result.`;

// 清單以外的狀態各說一句；只有 ok 才有清單（ADR-0330）
const LIST_STATE_MESSAGES: Record<Exclude<LocalFolderPage["state"], "ok">, string> = {
    offline: "folders_offline",
    waiting: "folders_waiting",
    stale: "folders_stale",
};

// 拿掉或改成只能讀失敗時的說法（ADR-0330 2b）；不認得的一律說「不確定有沒有改」
const REVOKE_CODE_MESSAGES: Record<string, string> = {
    not_found: "not_found",
    helper_exposed: "helper_exposed",
    bad_signature: "bad_signature",
    needs_new_pairing: "needs_new_pairing",
    io_error: "io_error",
    helper_offline: "helper_offline",
    helper_busy: "helper_busy",
    timed_out: "not_sent",
    pairing_changed: "not_sent",
};

const REVOKE_DENIED_MESSAGES: Partial<Record<ErrorCode, string>> = {
    LOCAL_HELPER_NOT_PAIRED_HUMAN: "not_paired_human",
    LOCAL_HELPER_NOT_PAIRED: "not_paired",
};

interface Message {
    key: string;
    values?: Record<string, string>;
}

function notice(folders: Folders): string | null {
    if (folders.kind === "denied") return "folders_denied";
    if (folders.kind === "failed") return "folders_failed";
    if (folders.kind === "loaded" && folders.data.state !== "ok") return LIST_STATE_MESSAGES[folders.data.state];
    return null;
}

function revokeMessage(outcome: RevokeOutcome): Message {
    if (outcome.kind === "denied") {
        return { key: (outcome.code && REVOKE_DENIED_MESSAGES[outcome.code]) || "denied" };
    }
    if (outcome.kind === "failed") return { key: "unknown" };
    const { status, code, name, removed, souls_kept } = outcome.result;
    if (status === "done") {
        const key = souls_kept ? "removed_souls_kept" : removed ? "removed" : "read_only";
        return { key, values: { name: name ?? "" } };
    }
    return { key: (code && REVOKE_CODE_MESSAGES[code]) || "unknown" };
}

interface Asking {
    folder: LocalFolderView;
    change: LocalRevokeRequest["change"];
}

interface LocalHelperFoldersProps {
    status: LocalHelperStatus;
    folders: Folders;
    /** 改好了，要重讀名單。 */
    onChanged: () => void;
}

/**
 * 小幫手開放了哪些資料夾（ADR-0330）：完整路徑只給配對的人看，以小幫手主視窗為準。
 * 這裡只能縮小（拿掉、改成只能讀，2b），按了先確認；加回或改回可以改要到主視窗。
 * 配對了就顯示：小幫手沒連上時看不到開放了哪些，但看得到還記得給哪些靈魂用、可以先拿掉（ADR-0376）。
 */
export function LocalHelperFolders({ status, folders, onChanged }: LocalHelperFoldersProps) {
    const { t } = useTranslation();
    const [asking, setAsking] = useState<Asking | null>(null);
    const { pending, outcome, revoke } = useLocalFolderRevoke();
    const souls = useLocalFolderSouls();
    const [outdated, setOutdated] = useState<Folders | null>(null);
    const latest = useRef(folders);
    useEffect(() => {
        latest.current = folders;
    }, [folders]);

    if (!status.paired) return null;

    const read = folders.kind === "loaded" ? folders.data : null;
    // 剛斷線、還沒重讀的那幾秒，手上的清單不算
    const list = status.online && read?.state === "ok" ? read : null;
    const message = !status.online && read ? LIST_STATE_MESSAGES.offline : notice(folders);
    const shown = list?.folders ?? [];
    const result = outcome ? revokeMessage(outcome) : null;
    // 改完、還沒重讀好：畫面上還是改之前的，先不能再勾
    const soulsPending = souls.pending || outdated === folders;

    const question = ({ folder, change }: Asking) => {
        if (change === "read_only") return "folders_confirm_read_only";
        return folder.executable ? "folders_confirm_remove_program" : "folders_confirm_remove";
    };

    const confirm = async (ask: Asking) => {
        setAsking(null);
        const next = await revoke({ name: ask.folder.name, path: ask.folder.path }, ask.change);
        if (next.kind === "result" && next.result.status === "done") onChanged();
    };

    const changeSouls = async (id: string, names: string[], give: boolean) => {
        await souls.change(id, names, give);
        setOutdated(latest.current);
        onChanged();
    };
    const soulsNotice = <LocalSoulsNotice outcome={souls.outcome} />;

    return (
        <div className="space-y-2">
            <p className="text-sm font-bold text-foreground">{t(`${PREFIX}folders_heading`)}</p>
            <p className="text-xs text-muted-foreground">{t(`${PREFIX}folders_help`)}</p>
            {message && <p className="text-sm text-muted-foreground">{t(`${PREFIX}${message}`)}</p>}
            {list?.exposed && <p className="text-sm text-destructive">{t(`${PREFIX}folders_exposed`)}</p>}
            {read?.souls_unreadable && <p className="text-sm text-destructive">{t(`${PREFIX}souls.unreadable`)}</p>}
            {list && shown.length === 0 && <p className="text-sm text-muted-foreground">{t(`${PREFIX}folders_empty`)}</p>}
            {list && shown.length > 0 && (
                <ul className="space-y-2">
                    {shown.map((folder) => (
                        <LocalHelperFolderRow
                            key={folder.id}
                            folder={folder}
                            canChange={!list.exposed}
                            disabled={pending}
                            onAsk={(change) => setAsking({ folder, change })}
                        >
                            <LocalFolderSouls
                                folder={folder}
                                choices={list.choices ?? []}
                                pending={soulsPending}
                                onChange={(names, give) => void changeSouls(folder.id, names, give)}
                            >
                                {souls.target === folder.id && soulsNotice}
                            </LocalFolderSouls>
                        </LocalHelperFolderRow>
                    ))}
                </ul>
            )}
            {shown.some((folder) => folder.executable) && (
                <p className="text-xs text-muted-foreground whitespace-pre-line">{t(`${PREFIX}program_folder_rules`)}</p>
            )}
            {list && list.omitted > 0 && (
                <p className="text-xs text-muted-foreground">{t(`${PREFIX}folders_omitted`, { count: list.omitted })}</p>
            )}
            <LocalRememberedFolders
                remembered={read?.remembered ?? []}
                pending={soulsPending}
                onForget={(folder) => void changeSouls(folder.id, folder.souls, false)}
            />
            {folders.kind !== "denied" && !shown.some((folder) => folder.id === souls.target) && soulsNotice}
            {list && asking && (
                <div className="space-y-2">
                    <p className="text-sm text-foreground">
                        {t(`${PREFIX}${question(asking)}`, { name: asking.folder.name })}
                    </p>
                    <div className="flex gap-2">
                        <Button size="sm" disabled={pending} onClick={() => void confirm(asking)}>
                            {t(`${PREFIX}confirm`)}
                        </Button>
                        <Button variant="outline" size="sm" onClick={() => setAsking(null)}>
                            {t(`${PREFIX}cancel`)}
                        </Button>
                    </div>
                </div>
            )}
            {pending && <p className="text-sm text-foreground">{t(`${PREFIX}folders_revoke_waiting`)}</p>}
            {!pending && result && (
                <p className="text-sm text-foreground">{t(`${RESULT_PREFIX}${result.key}`, result.values)}</p>
            )}
        </div>
    );
}
