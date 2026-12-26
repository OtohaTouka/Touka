import { useEffect, useRef, useState } from "react";
import type { TFunction } from "i18next";
import { useTranslation } from "react-i18next";
import { Button } from "@/components/ui/button";
import { useLocalFolderRevoke, type RevokeOutcome } from "@/hooks/settings/useLocalFolderRevoke";
import { useLocalFolderSouls } from "@/hooks/settings/useLocalFolderSouls";
import type { LocalHelperFolders as Folders } from "@/hooks/settings/useLocalHelperFolders";
import type { LocalWorkspaces } from "@/hooks/settings/useLocalWorkspace";
import type { ErrorCode } from "@/lib/error_codes";
import type { LocalFolderPage, LocalFolderView, LocalHelperStatus, LocalRevokeRequest } from "@/lib/types";
import { LocalFolderSouls, LocalSoulsNotice } from "./LocalFolderSouls";
import { LocalHelperFolderRow } from "./LocalHelperFolderRow";
import { LocalRememberedFolders } from "./LocalRememberedFolders";
import { LocalWorkspaceDialog } from "./LocalWorkspaceDialog";
import { canWiden, lackOf, quoted } from "./local_folder_words";

const PREFIX = "settings.local_helper_tab.";
const RESULT_PREFIX = `${PREFIX}revoke_result.`;

// 清單以外的狀態各說一句；只有 ok 才有清單（ADR-0330）
const LIST_STATE_MESSAGES: Record<Exclude<LocalFolderPage["state"], "ok">, string> = {
    offline: "folders_offline",
    waiting: "folders_waiting",
    stale: "folders_stale",
};

// 拿掉、改成只能讀或關掉上網失敗時的說法（ADR-0330 2b、ADR-0382）；不認得的一律說「不確定有沒有改」
const REVOKE_CODE_MESSAGES: Record<string, string> = {
    not_found: "not_found",
    helper_exposed: "helper_exposed",
    bad_signature: "bad_signature",
    needs_new_pairing: "needs_new_pairing",
    io_error: "io_error",
    run_not_executable: "not_found",
    stopped_not_saved: "stopped_not_saved",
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

interface Asking {
    folder: LocalFolderView;
    change: LocalRevokeRequest["change"];
}

/** 上次請小幫手改的結果。``sent`` 是按了確定的那一次：停了但沒存成時，拿掉的要說靈魂還記著。 */
function revokeMessages(outcome: RevokeOutcome, sent: Asking | null, t: TFunction): Message[] {
    if (outcome.kind === "denied") {
        return [{ key: (outcome.code && REVOKE_DENIED_MESSAGES[outcome.code]) || "denied" }];
    }
    if (outcome.kind === "failed") return [{ key: "unknown" }];
    const { status, code, name, removed, network, souls_kept, projects, projects_kept } = outcome.result;
    // 改成只能讀的，剛好變成可以跑程式時小幫手是整筆拿掉
    if (code === "stopped_not_saved" && sent && sent.change !== "no_network") {
        return [{ key: "removed_not_saved", values: { name: sent.folder.name } }];
    }
    if (status !== "done") return [{ key: (code && REVOKE_CODE_MESSAGES[code]) || "unknown" }];
    const changed = network === false ? "no_network" : "read_only";
    const key = souls_kept ? "removed_souls_kept" : removed ? "removed" : changed;
    const said: Message[] = [{ key, values: { name: name ?? "" } }];
    if (projects?.length) said.push({ key: "projects_left", values: { projects: quoted(t, projects) } });
    if (projects_kept) said.push({ key: "projects_kept" });
    return said;
}

interface LocalHelperFoldersProps {
    status: LocalHelperStatus;
    folders: Folders;
    /** 放寬設定要送到小幫手（ADR-0383）。 */
    work: LocalWorkspaces;
    /** 改好了，要重讀名單。 */
    onChanged: () => void;
}

/**
 * 小幫手開放了哪些資料夾（ADR-0330）：完整路徑只給配對的人看，以小幫手主視窗為準。
 * 縮小（拿掉、改成只能讀、關掉上網，2b）按了先確認就改；放寬要送到小幫手，人在電腦上按同意才算（ADR-0383）。
 * 配對了就顯示：小幫手沒連上時看不到開放了哪些，但看得到還記得給哪些靈魂用、可以先拿掉（ADR-0376）。
 */
export function LocalHelperFolders({ status, folders, work, onChanged }: LocalHelperFoldersProps) {
    const { t } = useTranslation();
    const [asking, setAsking] = useState<Asking | null>(null);
    // 按了確定的那一次，和收到結果時的清單（還在等是 null）；next 是之後的第一份，可能是改之前就在路上的
    // before：按確定的時候，從這一頁送的工作區設定是哪一件
    const [sent, setSent] = useState<(Asking & { seen: Folders | null; next?: Folders; before?: string }) | null>(null);
    const [undone, setUndone] = useState<RevokeOutcome | null>(null);
    const { pending, outcome, revoke } = useLocalFolderRevoke();
    const souls = useLocalFolderSouls();
    const [outdated, setOutdated] = useState<Folders | null>(null);
    const [taken, setTaken] = useState<string[]>([]); // 最近一次拿掉的靈魂
    const [widening, setWidening] = useState<LocalFolderView | null>(null);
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
    const latestOf = (folder: LocalFolderView) => shown.find((one) => one.id === folder.id) ?? folder;
    // 「已關掉」說到它從清單拿掉，或第二份以後的清單寫又可以上網為止（都是重新開放過），之後不再說
    const turnedOff = outcome?.kind === "result" && outcome.result.network === false && outcome !== undone;
    if (turnedOff && sent?.seen && sent.seen !== folders) {
        const now = shown.find((one) => one.id === sent.folder.id);
        if (list && (!now || (now.network && sent.next && sent.next !== folders))) setUndone(outcome);
        else if (!sent.next) setSent({ ...sent, next: folders });
    }
    // 縮小之後，同一個資料夾又從這一頁放寬或開放好了：上次的結果不再說
    const own = work.own;
    const widened = own?.state === "done" && own.id === sent?.folder.id && own.ticket !== sent.before;
    if (widened && outcome && outcome !== undone) setUndone(outcome);
    const results = outcome && outcome !== undone ? revokeMessages(outcome, sent, t) : [];
    // 改完、還沒重讀好：畫面上還是改之前的，先不能再勾
    const soulsPending = souls.pending || outdated === folders;

    // 問題照最新的清單問；清單上已經是那樣、或會變成別的動作（可以跑程式的改成只能看是整筆拿掉），就收起來
    const ask = asking && { ...asking, folder: latestOf(asking.folder) };
    const moot =
        (ask?.change === "no_network" && !ask.folder.network) ||
        (ask?.change === "read_only" && (ask.folder.executable || !ask.folder.writable));
    if (moot) setAsking(null);

    const question = ({ folder, change }: Asking) => {
        if (change === "read_only") return "folders_confirm_read_only";
        if (change === "no_network") return "folders_confirm_no_network";
        return folder.executable ? "folders_confirm_remove_program" : "folders_confirm_remove";
    };

    /** 拿掉資料夾時，用它的專案會怎樣（照最新的名單）；讀不到不能當成沒有。 */
    const projectsWarning = ({ folder, change }: Asking) => {
        if (change !== "remove") return null;
        const names = (folder.projects ?? []).map((one) => one.name);
        if (names.length) return t(`${PREFIX}folders_confirm_projects`, { projects: quoted(t, names) });
        return read?.projects_unread ? t(`${PREFIX}folders_confirm_projects_unread`) : null;
    };

    const looks = list?.sets_workspaces === true;
    /** 剛拿掉的靈魂，從專案還用得到這個資料夾（共有的、不在了的、能力沒勾的，專案的也用不到）。 */
    const stillByProject = (folder: LocalFolderView) => {
        const able = (list?.choices ?? []).filter(
            (soul) => !soul.shared && lackOf(folder, soul.missing_tools, looks)?.key !== "missing_tool",
        );
        const names = taken.filter((id) => able.some((soul) => soul.id === id));
        if (souls.outcome?.kind !== "done" || !names.length || !folder.projects?.length) return "";
        const projects = quoted(t, folder.projects.map((one) => one.name));
        return t(`${PREFIX}souls.still_by_project`, { souls: quoted(t, names), projects });
    };

    const confirm = async (ask: Asking) => {
        setAsking(null);
        const asked = { ...ask, before: work.own?.ticket };
        setSent({ ...asked, seen: null });
        const next = await revoke({ name: ask.folder.name, path: ask.folder.path }, ask.change);
        setSent({ ...asked, seen: latest.current });
        if (next.kind === "result" && next.result.status === "done") onChanged();
    };

    const changeSouls = async (id: string, names: string[], give: boolean) => {
        setTaken(give ? [] : names);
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
                            onWiden={work.available && canWiden(folder) ? () => setWidening(folder) : undefined}
                            onAsk={(change) => setAsking({ folder, change })}
                        >
                            <LocalFolderSouls
                                folder={folder}
                                choices={list.choices ?? []}
                                looks={looks}
                                projectsUnread={list.projects_unread}
                                soulsUnreadable={list.souls_unreadable}
                                pending={soulsPending}
                                onChange={(names, give) => void changeSouls(folder.id, names, give)}
                            >
                                {souls.target === folder.id && (
                                    <LocalSoulsNotice outcome={souls.outcome} also={stillByProject(folder)} />
                                )}
                            </LocalFolderSouls>
                        </LocalHelperFolderRow>
                    ))}
                </ul>
            )}
            {/* 放在清單外面：填到一半清單不見（斷線、沒讀到）也還在 */}
            {widening && <LocalWorkspaceDialog work={work} folder={latestOf(widening)} onClose={() => setWidening(null)} />}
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
            {list && ask && !moot && (
                <div className="space-y-2">
                    <p className="text-sm text-foreground">
                        {t(`${PREFIX}${question(ask)}`, { name: ask.folder.name })}
                    </p>
                    {ask.change === "remove" && ask.folder.executable && ask.folder.network === false && (
                        <p className="text-sm text-foreground">{t(`${PREFIX}folders_confirm_reopens_online`)}</p>
                    )}
                    {projectsWarning(ask) && <p className="text-sm text-foreground">{projectsWarning(ask)}</p>}
                    <div className="flex gap-2">
                        <Button size="sm" disabled={pending} onClick={() => void confirm(ask)}>
                            {t(`${PREFIX}confirm`)}
                        </Button>
                        <Button variant="outline" size="sm" onClick={() => setAsking(null)}>
                            {t(`${PREFIX}cancel`)}
                        </Button>
                    </div>
                </div>
            )}
            {pending && <p className="text-sm text-foreground">{t(`${PREFIX}folders_revoke_waiting`)}</p>}
            {!pending && results.map(({ key, values }) => (
                <p key={key} className="text-sm text-foreground">{t(`${RESULT_PREFIX}${key}`, values)}</p>
            ))}
        </div>
    );
}
