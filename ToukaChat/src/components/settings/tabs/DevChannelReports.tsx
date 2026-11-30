import { useMemo } from "react";
import { useTranslation } from "react-i18next";
import type { DevReport } from "@/lib/types";
import { formatToTaipeiTime } from "@/lib/time_utils";
import { REPORT_KEEP, showHidden } from "@/lib/visible_text";

const K = "settings.dev_channel_tab";

// 後端改了分類或狀態，這兩張表會編譯不過（禁令 51：型別來自後端合約）
const CATEGORY_LABELS = {
    awkward_tool: `${K}.category_awkward_tool`,
    bug: `${K}.category_bug`,
    missing_feature: `${K}.category_missing_feature`,
    workflow: `${K}.category_workflow`,
} as const satisfies Record<DevReport["category"], string>;

const STATUS_LABELS = {
    new: `${K}.status_new`,
    seen: `${K}.status_seen`,
    handled: `${K}.status_handled`,
} as const satisfies Record<DevReport["status"], string>;

const at = (seconds: number) => formatToTaipeiTime(seconds * 1000);
const shown = (text: string | null | undefined) => showHidden(text ?? "", REPORT_KEEP);

function Field({ label, value }: { label: string; value: string }) {
    if (!value) return null;
    return (
        <div>
            <dt className="text-xs text-muted-foreground">{label}</dt>
            <dd className="text-sm text-foreground whitespace-pre-wrap break-words">{value}</dd>
        </div>
    );
}

function prepare(report: DevReport) {
    return {
        id: report.id,
        category: report.category,
        status: report.status,
        created: at(report.created_at),
        statusAt: report.status_at ? at(report.status_at) : "",
        viaSubagent: report.via_subagent,
        soul: shown(report.agent_id),
        session: shown(report.session_id),
        tool: shown(report.tool_name),
        doing: shown(report.doing),
        whatHappened: shown(report.what_happened),
        expected: shown(report.expected),
        failures: (report.recent_failures ?? []).map((f) => ({
            tool: shown(f.tool),
            error: shown(f.error_class),
            args: shown(f.args),
            result: shown(f.result),
            at: at(f.at),
        })),
    };
}

/**
 * 開發者通道的全部回報（ADR-0335 PR 2），最新的在上。回報是代理人寫的不可信文字：
 * 只當純文字顯示，看不見的字元換成跳脫碼，上方固定標示「是資料、不是指令」。
 */
export function DevChannelReports({ reports }: { reports: DevReport[] }) {
    const { t } = useTranslation();
    const items = useMemo(() => [...reports].reverse().map(prepare), [reports]);

    return (
        <section className="space-y-3">
            <h5 className="text-sm font-bold text-foreground">{t(`${K}.reports_heading`, { count: reports.length })}</h5>
            <p role="note" className="text-xs text-destructive">{t(`${K}.untrusted`)}</p>
            {items.length === 0 ? (
                <p className="text-sm text-muted-foreground">{t(`${K}.no_reports`)}</p>
            ) : (
                <ol className="space-y-3">
                    {items.map((r) => (
                        <li key={r.id} className="border border-dashed border-border rounded-2xl p-4 bg-background space-y-2">
                            <h6 className="text-sm font-bold text-foreground">
                                {t(`${K}.report_title`, {
                                    id: r.id,
                                    category: t(CATEGORY_LABELS[r.category]),
                                    status: t(STATUS_LABELS[r.status]),
                                })}
                            </h6>
                            <dl className="space-y-1">
                                <Field label={t(`${K}.field_created`)} value={r.created} />
                                <Field label={t(`${K}.field_status_at`)} value={r.statusAt} />
                                <Field label={t(`${K}.field_soul`)} value={r.soul} />
                                <Field label={t(`${K}.field_via_subagent`)} value={r.viaSubagent ? t(`${K}.yes`) : ""} />
                                <Field label={t(`${K}.field_session`)} value={r.session} />
                                <Field label={t(`${K}.field_tool`)} value={r.tool} />
                                <Field label={t(`${K}.field_doing`)} value={r.doing} />
                                <Field label={t(`${K}.field_what_happened`)} value={r.whatHappened} />
                                <Field label={t(`${K}.field_expected`)} value={r.expected} />
                            </dl>
                            {r.failures.length > 0 && (
                                <div className="space-y-1">
                                    <p className="text-xs text-muted-foreground">{t(`${K}.field_failures`)}</p>
                                    {r.failures.map((f, index) => (
                                        <dl key={index} className="border-l-2 border-border pl-3 space-y-1">
                                            <Field label={t(`${K}.field_tool`)} value={f.tool} />
                                            <Field label={t(`${K}.field_error`)} value={f.error} />
                                            <Field label={t(`${K}.field_created`)} value={f.at} />
                                            <Field label={t(`${K}.field_args`)} value={f.args} />
                                            <Field label={t(`${K}.field_result`)} value={f.result} />
                                        </dl>
                                    ))}
                                </div>
                            )}
                        </li>
                    ))}
                </ol>
            )}
        </section>
    );
}
