import type { TFunction } from "i18next";
import type { ShownWorkspace, WorkspaceRefusal } from "@/hooks/settings/useLocalWorkspace";
import type { ErrorCode } from "@/lib/error_codes";
import { errorMsg } from "@/lib/error_handler";

const TAB = "settings.local_helper_tab.";
const PREFIX = `${TAB}workspace.`;

/** 沒有送出、沒有做的代碼對到哪一句（`settings.local_helper_tab` 底下）；不在這裡的一律說不確定。 */
export const REASONS: Record<string, string> = {
    // Touka 送出前就擋下的
    list_not_ready: "workspace.reason.list_not_ready",
    workspace_listed: "workspace.reason.workspace_listed",
    workspace_not_listed: "workspace.reason.workspace_not_listed",
    workspace_changed: "workspace.reason.workspace_changed",
    workspace_busy: "workspace.reason.workspace_busy",
    // 小幫手，或沒有交到小幫手
    not_opened: "workspace.reason.not_opened",
    no_decision: "workspace.reason.no_decision",
    no_change: "workspace.reason.no_change",
    exec_remove_only: "workspace.reason.exec_remove_only",
    python_only_new: "workspace.reason.python_only_new",
    lease_not_with_this: "workspace.reason.lease_not_with_this",
    bad_request: "workspace.reason.helper_fault",
    internal: "workspace.reason.helper_fault",
    helper_offline: "open_result.helper_offline",
    helper_too_old: "open_result.too_old",
    helper_exposed: "open_result.helper_exposed",
    helper_busy: "open_result.helper_busy",
    open_paused: "open_result.open_paused",
    approval_busy: "workspace.reason.approval_busy",
    approval_cooldown: "open_result.approval_cooldown",
    bad_signature: "open_result.bad_signature",
    needs_new_pairing: "open_result.needs_new_pairing",
    pairing_changed: "open_result.pairing_changed",
    timed_out: "open_result.timed_out",
    io_error: "revoke_result.io_error",
};
const AGREED = "workspace.reason.agreed";
const ALREADY_OPEN = "lease_not_with_this";

const REFUSED: Partial<Record<ErrorCode, string>> = {
    LOCAL_HELPER_NOT_PAIRED_HUMAN: `${TAB}open_result.not_paired_human`,
    LOCAL_HELPER_NOT_PAIRED: `${TAB}open_result.not_paired`,
    AUTH_STEP_UP_REQUIRED: "projects.place.codes.AUTH_STEP_UP_REQUIRED",
};

function reason(t: TFunction, code: string | null | undefined): string | null {
    if (code == null) return t(`${TAB}${AGREED}`);
    return Object.hasOwn(REASONS, code) ? t(`${TAB}${REASONS[code]}`) : null;
}

/** 按了「送到小幫手」，但沒有送出去：為什麼。 */
export function refusalText(t: TFunction, refusal: WorkspaceRefusal): string {
    const notSent = (why: string) => t(`${PREFIX}not_sent`, { why });
    if (refusal.kind === "failed") return t(`${TAB}open_result.failed`);
    if (refusal.kind === "invalid") return notSent(t(`${TAB}open_result.invalid_path`));
    if (refusal.kind === "not_done") {
        const why = reason(t, refusal.code);
        return why ? notSent(why) : t(`${TAB}revoke_result.unknown`);
    }
    const { code } = refusal;
    if (code === null) return notSent(t(`${TAB}open_result.denied`));
    const known = REFUSED[code];
    return notSent(known ? t(known) : errorMsg(code));
}

// 別的分頁送的，這幾種也要人管
const LEASE_NEEDS_YOU: readonly unknown[] = ["not_started", "paused", "unsure"];

/** 送出去的那一件做到哪裡；沒有要說的是空的。不是這一頁送的，都做好了就不說。 */
export function workspaceLines(t: TFunction, shown: ShownWorkspace): string[] {
    const { state, code, name, mine, program, lease } = shown;
    const way = shown.adding ? "added" : "widened";
    const say = (key: string, why?: string) => t(`${PREFIX}${key}`, { name, why });
    if (state === "asking") return [say(state)];
    if (state === "checking") return [say(state), ...(lease ? [say("lease_waiting")] : [])];
    if (state === "done") {
        const unsaved = shown.souls_saved === false;
        const leased = lease && (mine || LEASE_NEEDS_YOU.includes(lease)) ? [say(`lease_${lease}`)] : [];
        if (!mine && !unsaved && !leased.length) return [];
        const programs = mine && program ? [...(lease ? [] : [say("done_program")]), say("done_python")] : [];
        return [say(`done_${way}`), ...(unsaved ? [say("souls_not_saved")] : []), ...leased, ...programs];
    }
    // 本來就開著：不是「沒有開放」，也自己說了沒有開租約
    if (state === "not_done" && code === ALREADY_OPEN) return [say(`reason.${ALREADY_OPEN}`)];
    const why = state === "not_done" ? reason(t, code) : null;
    const neither = lease === "not_started" && state === "not_done";
    const leased = lease ? [say(neither ? "lease_neither" : `lease_${lease}`)] : [];
    return [why ? say(`not_${way}`, why) : say(`unsure_${way}`), ...leased];
}
