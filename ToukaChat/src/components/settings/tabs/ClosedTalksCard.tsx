import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { useClosedTalks } from "@/hooks/settings/useClosedTalks";
import { useConfirmToast } from "@/hooks/useConfirmToast";
import { useSessionList } from "@/lib/providers/SessionListProvider";
import { canonicalSoulId } from "@/lib/session_tree";
import { formatToTaipeiTime } from "@/lib/time_utils";

const TAB = "settings.general_tab.";
const KEY = `${TAB}closed_talks_`;

/** 讓靈魂想得起以前的對話（ADR-0277）：一開始都不勾，他自己挑或全選；一段都沒有就不出現。 */
export function ClosedTalksCard() {
    const { t } = useTranslation();
    const { sessions } = useSessionList();
    const { confirmToast } = useConfirmToast();
    const { ids, leftOut, busy, open } = useClosedTalks();
    const [picked, setPicked] = useState<string[]>([]);
    const talks = sessions.filter(one => ids.includes(one.id));
    const chosen = talks.map(one => one.id).filter(id => picked.includes(id));
    const all = chosen.length === talks.length;
    const openChosen = async () => {
        // 打開過的不留著勾：之後又回到清單（再換靈魂）時，要他重新挑
        if (await open(chosen)) setPicked(now => now.filter(id => !chosen.includes(id)));
    };
    if (!talks.length && !leftOut) return null;
    return (
        <section className="space-y-3 pt-4">
            <h4 className="text-sm font-bold text-foreground">{t(`${KEY}heading`)}</h4>
            {talks.length > 0 && <>
                <p className="text-xs text-muted-foreground">{t(`${KEY}desc`)}</p>
                <div className="custom-scrollbar max-h-56 space-y-2 overflow-y-auto pr-2">
                    {talks.map(one => (
                        <label key={one.id} className="flex items-center gap-3 rounded-xl border border-border p-3">
                            <Checkbox
                                checked={picked.includes(one.id)}
                                onCheckedChange={on => setPicked(on === true ? [...picked, one.id] : picked.filter(id => id !== one.id))}
                            />
                            <span className="min-w-0 flex-1">
                                <span className="block truncate text-sm text-foreground">{one.title || t(`${TAB}untitled_session`)}</span>
                                <span className="text-xs text-muted-foreground">
                                    {[canonicalSoulId(one.agent_id ?? ""), formatToTaipeiTime(one.updatedAt),
                                        t('sidebar.session_item.round_count', { count: one.round_count ?? 0 })].join(" · ")}
                                </span>
                            </span>
                        </label>
                    ))}
                </div>
                <div className="flex flex-wrap gap-2">
                    <Button variant="outline" onClick={() => setPicked(all ? [] : talks.map(one => one.id))}>
                        {t(all ? `${TAB}deselect_all` : `${TAB}select_all_sessions`)}
                    </Button>
                    <Button
                        disabled={busy || !chosen.length}
                        onClick={() => confirmToast(t(`${KEY}confirm`, { count: chosen.length }), openChosen)}
                    >
                        {t(`${KEY}open`, { count: chosen.length })}
                    </Button>
                </div>
            </>}
            {leftOut > 0 && <p className="text-xs text-muted-foreground">{t(`${KEY}left_out`, { count: leftOut })}</p>}
        </section>
    );
}
