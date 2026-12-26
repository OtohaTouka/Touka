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

/** 停用的可以跑程式資料夾：要重新開放。一般的暫停中是別的原因（例如裡面有 .git），再送一次也不會好。 */
export function isStopped({ executable, usable }: Pick<LocalFolderView, "executable" | "usable">): boolean {
    return !!executable && !usable;
}

/**
 * 從 Touka 還能放寬什麼（ADR-0383）：一般的可以改成可以改、可以跑程式；可以跑程式的打開上網，或重新開放停用的。
 * 小幫手沒說能不能上網的，Touka 不會送。
 */
export function canWiden({ executable, network, usable }: LocalFolderView): boolean {
    return !executable || (network != null && !(network && usable));
}

/**
 * 靈魂的能力少勾了哪個工具、會怎樣：`missing_tool` 是用不到，`only_looks` 是只能看。
 * ``looks``：小幫手 0.19.0 起，可以跑程式的資料夾用檔案工具也看得到（ADR-0353）。
 */
export function lackOf(
    { executable }: Pick<LocalFolderView, "executable">,
    missing: string[] = [],
    looks: boolean,
): { key: "missing_tool" | "only_looks"; tool: string } | null {
    const tool = executable ? "local_terminal" : "local_files";
    if (!missing.includes(tool)) return null;
    return { key: executable && looks && !missing.includes("local_files") ? "only_looks" : "missing_tool", tool };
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
