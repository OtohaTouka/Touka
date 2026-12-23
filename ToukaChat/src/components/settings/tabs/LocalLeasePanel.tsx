import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Button } from "@/components/ui/button";
import { useLocalLease } from "@/hooks/settings/useLocalLease";
import { LocalHelperSetupSteps } from "./LocalHelperSetupSteps";
import { durationText } from "./localHelperText";

const TAB = "settings.local_helper_tab.";
const PREFIX = `${TAB}lease.`;
// 意思一樣的幾種代碼共用一句：Touka 資料夾權限的、跑太多的
const SAME_WORDS = /^(lease_folder|run_too)_.+$/;
const ASKS_PAUSED = "asks_paused";

interface LocalLeasePanelProps {
    /** 有沒有可以跑程式、現在也用得到的資料夾。 */
    programFolder: boolean;
}

/**
 * 租約：靈魂現在能不能在這台電腦上跑程式，一種狀態一句話（ADR-0353 PR 7b）。以小幫手為準；
 * 這裡只能要求結束，要等小幫手說結束了才算。
 */
export function LocalLeasePanel({ programFolder }: LocalLeasePanelProps) {
    const { t } = useTranslation();
    const { lease, sending, problem, end } = useLocalLease();
    // 記住要結束的是哪一個：確認到一半換了租約，不會結束到新的
    const [asked, setAsked] = useState<string | null>(null);
    if (lease.kind === "loading") return null;
    const seen = lease.kind === "loaded" ? lease.data : null;
    const over = seen?.state === "none" || seen?.state === "ended";
    const held = seen?.state === "active" || seen?.state === "paused" ? (seen.lease_id ?? null) : null;

    // 沒送到的那個租約已經在結束、換掉了，就不用再說
    const settled = over || seen?.state === "ending";
    const unsure = !settled && (problem?.kind === "changed" || held === null || held === problem?.lease);

    const words = (codes: readonly string[]) => [
        ...new Set(codes.map((code) => t([`${PREFIX}why.${code.replace(SAME_WORDS, "$1")}`, `${PREFIX}why.other`]))),
    ];
    const paused = seen?.paused ?? [];
    const blocked = (seen?.blocked ?? []).filter((code) => !paused.includes(code));

    const confirm = (leaseId: string) => {
        setAsked(null);
        void end(leaseId);
    };

    return (
        <div className="space-y-2">
            <p className="text-sm font-bold text-foreground">{t(`${PREFIX}title`)}</p>
            {over && seen?.last_end && (
                <p className="text-sm text-muted-foreground">
                    {t([`${PREFIX}end_by.${seen.last_end.reason}`, `${PREFIX}end_by.other`])}
                </p>
            )}
            <p className="text-sm text-foreground">
                {t(`${PREFIX}${seen === null ? lease.kind : over ? "none" : seen.state}`, {
                    left: durationText(t, seen?.remaining_seconds ?? 0, Math.ceil),
                    reason: words(paused).join(t(`${PREFIX}separator`)),
                })}
            </p>
            {words(blocked.filter((code) => code !== ASKS_PAUSED)).map((reason) => (
                <p key={reason} className="text-sm text-status-warning">{t(`${PREFIX}blocked`, { reason })}</p>
            ))}
            {blocked.includes(ASKS_PAUSED) && <p className="text-sm text-status-warning">{t(`${PREFIX}${ASKS_PAUSED}`)}</p>}
            {held !== null && asked !== held && (
                <Button variant="outline" size="sm" disabled={sending} onClick={() => setAsked(held)}>
                    {t(`${PREFIX}end`)}
                </Button>
            )}
            {held !== null && asked === held && (
                <div className="space-y-2">
                    <p className="text-sm text-foreground">{t(`${PREFIX}end_confirm`)}</p>
                    <div className="flex gap-2">
                        <Button size="sm" onClick={() => confirm(held)}>{t(`${TAB}confirm`)}</Button>
                        <Button variant="outline" size="sm" onClick={() => setAsked(null)}>{t(`${TAB}cancel`)}</Button>
                    </div>
                </div>
            )}
            {problem && unsure && <p role="status" className="text-sm text-foreground">{t(`${PREFIX}end_${problem.kind}`)}</p>}
            {lease.kind !== "denied" && <LocalHelperSetupSteps done={{ lease: held !== null, folder: programFolder }} />}
        </div>
    );
}
