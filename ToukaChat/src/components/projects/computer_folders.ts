import type { LocalHelperFolders } from "@/hooks/settings/useLocalHelperFolders";
import type { LocalFolderView, ProjectFolder } from "@/lib/types";

const PAGE = "settings.local_helper_tab.";
const HELPER = "projects.place.helper.";

export interface ShownFolder extends ProjectFolder {
    /** 現在能做什麼（`projects.place.way` 底下的）；看不出來時沒有。 */
    way?: "read_only" | "writable" | "executable" | "paused" | "closed";
}

/** 小幫手現在開放的；`null` 是看不出來，不能當成一個都沒開。 */
export function openFolders(read: LocalHelperFolders | null): LocalFolderView[] | null {
    if (read?.kind !== "loaded" || read.data.state !== "ok" || read.data.exposed) return null;
    return read.data.folders ?? [];
}

/** 整塊的狀態，只說一次（翻譯的 key）；正常、還在讀時沒有。`read` 是 `null`：不是管理員，不問小幫手。 */
export function helperNotice(read: LocalHelperFolders | null): string | null {
    if (!read) return `${HELPER}not_admin`;
    if (read.kind === "denied") return "projects.place.codes.LOCAL_HELPER_NOT_PAIRED_HUMAN";
    if (read.kind === "failed") {
        return read.code === "LOCAL_HELPER_NOT_PAIRED" ? `${HELPER}not_paired` : `${PAGE}folders_failed`;
    }
    if (read.kind === "loading") return null;
    if (read.data.exposed) return `${PAGE}folders_exposed`;
    return read.data.state === "ok" ? null : `${PAGE}folders_${read.data.state}`;
}

export function wayOf(folder: LocalFolderView): ShownFolder["way"] {
    if (!folder.usable) return "paused";
    if (folder.executable) return "executable";
    return folder.writable ? "writable" : "read_only";
}

/** 選了的每一個現在怎樣；名稱以小幫手現在說的為準。名單沒列完時，找不到的不能說成沒開放。 */
export function shownFolders(chosen: ProjectFolder[], read: LocalHelperFolders | null): ShownFolder[] {
    const open = openFolders(read);
    if (!open || read?.kind !== "loaded") return chosen;
    const missing = read.data.omitted ? undefined : "closed";
    return chosen.map(({ key, name }) => {
        const now = open.find((one) => one.id === key);
        return now ? { key, name: now.name, way: wayOf(now) } : { key, name, way: missing };
    });
}
