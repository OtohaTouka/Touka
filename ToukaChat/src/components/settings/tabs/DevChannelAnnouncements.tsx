import { useMemo } from "react";
import { useTranslation } from "react-i18next";
import type { DevAnnouncement } from "@/lib/types";
import { formatToTaipeiTime } from "@/lib/time_utils";
import { ANNOUNCEMENT_KEEP, showHidden } from "@/lib/visible_text";

const K = "settings.dev_channel_tab";

/** 開發者通道的全部公告（ADR-0335 PR 2），最新的在上；保留換行與 tab，其他看不見的字元換成跳脫碼。 */
export function DevChannelAnnouncements({ announcements }: { announcements: DevAnnouncement[] }) {
    const { t } = useTranslation();
    const separator = t(`${K}.targets_separator`);
    const items = useMemo(
        () =>
            [...announcements].reverse().map((a) => ({
                id: a.id,
                at: formatToTaipeiTime(a.created_at * 1000),
                text: showHidden(a.text, ANNOUNCEMENT_KEEP),
                targets: a.targets ? showHidden(a.targets.join(separator), ANNOUNCEMENT_KEEP) : null,
            })),
        [announcements, separator],
    );

    return (
        <section className="space-y-3">
            <h5 className="text-sm font-bold text-foreground">
                {t(`${K}.announcements_heading`, { count: announcements.length })}
            </h5>
            {items.length === 0 ? (
                <p className="text-sm text-muted-foreground">{t(`${K}.no_announcements`)}</p>
            ) : (
                <ol className="space-y-3">
                    {items.map((a) => (
                        <li key={a.id} className="border border-border rounded-2xl p-4 bg-background space-y-1">
                            <h6 className="text-xs text-muted-foreground">{t(`${K}.announcement_title`, { id: a.id, at: a.at })}</h6>
                            <div className="text-xs text-muted-foreground">
                                {a.targets === null ? (
                                    t(`${K}.targets_all`)
                                ) : (
                                    <>
                                        {t(`${K}.targets_some`)}
                                        <span className="break-words">{a.targets}</span>
                                    </>
                                )}
                            </div>
                            <p className="text-sm text-foreground whitespace-pre-wrap break-words">{a.text}</p>
                        </li>
                    ))}
                </ol>
            )}
        </section>
    );
}
