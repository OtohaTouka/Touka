import type { TFunction } from "i18next";
import type { LocalBridgeRead } from "@/hooks/settings/useLocalBridgeRead";
import type { LocalLeaseStatus } from "@/lib/types";

const TAB = "settings.local_helper_tab.";
const PREFIX = `${TAB}lease.`;
// 意思一樣的幾種代碼共用一句：Touka 資料夾權限的、跑太多的
const SAME_WORDS = /^(lease_folder|run_too)_.+$/;
// 這幾種小幫手真的不讓開租約；其他的（跑太多、要按的暫停中）只是現在不能開新的程式
const HOLDS = /^(lease_.+|run_not_stopped|helper_closing)$/;

/** 為什麼暫停、為什麼不能開新的程式；意思一樣的只說一次。 */
export function leaseReasons(t: TFunction, codes: readonly string[]): string[] {
    return [...new Set(codes.map((code) => t([`${PREFIX}why.${code.replace(SAME_WORDS, "$1")}`, `${PREFIX}why.other`])))];
}

/** 開放資料夾時能不能順便開租約（ADR-0398）：`null` 不用問，空的可以，其他是現在不行的原因。 */
export function leaseHold(t: TFunction, lease: LocalBridgeRead<LocalLeaseStatus>): string | null {
    if (lease.kind === "loading") return t(`${TAB}workspace.lease_looking`);
    if (lease.kind === "denied") return null;
    const seen = lease.kind === "loaded" ? lease.data : null;
    if (seen?.state === "active" || seen?.state === "paused") return null;
    if (seen?.state !== "none" && seen?.state !== "ended") return t(`${TAB}workspace.lease_unclear`);
    const holding = (seen.blocked ?? []).filter((code) => HOLDS.test(code));
    if (holding.length === 0) return "";
    return t(`${TAB}workspace.lease_not_now`, { reason: leaseReasons(t, holding).join(t(`${PREFIX}separator`)) });
}
