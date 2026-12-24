import type { TFunction } from "i18next";
import type { LocalFolderView } from "@/lib/types";

const PREFIX = "settings.local_helper_tab.souls.";
const SEPARATOR = "settings.local_helper_tab.open_result.contained_separator";

export function joined(t: TFunction, names: string[]): string {
    return names.join(t(SEPARATOR));
}

/** 「甲」、「乙」：放在句子裡的名稱。 */
export function quoted(t: TFunction, names: string[]): string {
    return joined(t, names.map((name) => t(`${PREFIX}quoted`, { name })));
}

/** 靈魂要勾了這個工具，才用得到這個資料夾。 */
export function toolFor(folder: LocalFolderView): string {
    return folder.executable ? "local_terminal" : "local_files";
}

interface WhoMayUse {
    text: string;
    /** 看起來誰都還不能用，要去選。 */
    nobody?: true;
}

/**
 * 一個資料夾現在誰能用：挑好的靈魂、用它的專案的對話（ADR-0376、0378）。
 * 兩樣是分開的依據，其中一樣讀不到時，不能說成沒有。
 */
export function whoMayUse(
    t: TFunction,
    folder: LocalFolderView,
    unread: { souls: boolean; projects: boolean },
): WhoMayUse[] {
    const lines: WhoMayUse[] = [];
    const projects = quoted(t, (folder.projects ?? []).map((one) => one.name));
    const picked = folder.souls.length > 0;
    if (picked) lines.push({ text: t(`${PREFIX}picked`, { names: joined(t, folder.souls) }) });
    const other = picked || unread.souls;
    if (projects) lines.push({ text: t(`${PREFIX}${other ? "projects_too" : "projects_only"}`, { projects }) });
    else if (unread.projects && other) lines.push({ text: t(`${PREFIX}projects_too_unread`) });
    else if (!other) lines.push({ text: t(`${PREFIX}${unread.projects ? "none_projects_unread" : "none"}`), nobody: true });
    return lines;
}
