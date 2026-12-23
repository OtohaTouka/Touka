import type { TFunction } from "i18next";
import { useTranslation } from "react-i18next";
import { Button } from "@/components/ui/button";
import { useLocalRuns } from "@/hooks/settings/useLocalRuns";
import type { LocalRunEndedView } from "@/lib/types";
import { showWords } from "@/lib/visible_text";
import { durationText } from "./localHelperText";
import { LocalRunRow } from "./LocalRunRow";

const PREFIX = "settings.local_helper_tab.runs.";
const LABEL_LENGTH = 80;

function endedText(t: TFunction, row: LocalRunEndedView): string {
    const ended = row.code === null ? "no_code" : row.code === 0 ? "done" : "code";
    const why = t([`${PREFIX}why.${row.why === "ended" ? ended : row.why}`, `${PREFIX}why.other`], { code: row.code });
    return t(`${PREFIX}ended`, { time: durationText(t, row.ended_seconds_ago, Math.floor), why });
}

/**
 * 靈魂在這台電腦上跑的程式：在跑的可以停，跑完的只列最近幾個（ADR-0353 PR 7b）。
 * 停止算人說不，所以旁邊寫清楚；小幫手的視窗在等人時只提示，不給停止（可能是搬移清單）。
 */
export function LocalRunsPanel() {
    const { t } = useTranslation();
    const { runs, sending, answer, stop } = useLocalRuns();
    // 不是配對的人：租約那一塊已經說了
    if (runs.kind === "loading" || runs.kind === "denied") return null;
    const list = runs.kind === "loaded" && runs.data.state === "ok" ? runs.data : null;
    const running = list?.running ?? [];
    const recent = list?.recent ?? [];

    return (
        <div className="space-y-2">
            <p className="text-sm font-bold text-foreground">{t(`${PREFIX}title`)}</p>
            {list?.waiting && <p className="text-sm text-status-warning">{t(`${PREFIX}waiting`)}</p>}
            {running.length === 0 && (
                <p className="text-sm text-muted-foreground">
                    {t(`${PREFIX}${list ? "empty" : runs.kind === "failed" ? "failed" : "unseen"}`)}
                </p>
            )}
            {running.length > 0 && (
                <>
                    <p className="text-xs text-muted-foreground">{t(`${PREFIX}stop_note`)}</p>
                    <ul className="space-y-2">
                        {running.map((row) => {
                            const stopping = row.stopping || sending.includes(row.job);
                            const time = durationText(t, row.seconds, Math.floor);
                            return (
                                <LocalRunRow key={row.job} row={row} state={t(`${PREFIX}running`, { time })}>
                                    <Button
                                        variant="outline"
                                        size="sm"
                                        disabled={stopping}
                                        aria-label={t("chat.commands.stop_one", { command: showWords(row.command.slice(0, LABEL_LENGTH)) })}
                                        onClick={() => void stop(row.job)}
                                    >
                                        {t(stopping ? "chat.commands.stopping" : "chat.commands.stop")}
                                    </Button>
                                </LocalRunRow>
                            );
                        })}
                    </ul>
                </>
            )}
            {answer && <p role="status" className="text-sm text-foreground">{t(`${PREFIX}answer.${answer}`)}</p>}
            {recent.length > 0 && (
                <>
                    <p className="text-xs text-muted-foreground">{t(`${PREFIX}recent`)}</p>
                    <ul className="space-y-2">
                        {recent.map((row) => <LocalRunRow key={row.job} row={row} state={endedText(t, row)} />)}
                    </ul>
                </>
            )}
        </div>
    );
}
