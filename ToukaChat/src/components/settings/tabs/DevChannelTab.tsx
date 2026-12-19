import { useTranslation } from "react-i18next";
import { MessagesSquare } from "lucide-react";
import { Button } from "@/components/ui/button";
import { useDevChannelHistory } from "@/hooks/settings/useDevChannelHistory";
import { DevChannelAnnouncements } from "./DevChannelAnnouncements";
import { DevChannelReports } from "./DevChannelReports";
import { DevChannelSwitchCard } from "./DevChannelSwitchCard";

const K = "settings.dev_channel_tab";

/**
 * 開發者通道設定頁（ADR-0335 PR 2，只給人類管理員）：開關與憑證（DevChannelSwitchCard），
 * 以及全部回報與公告。讀不到時照實說，不顯示成沒有回報。
 */
export function DevChannelTab() {
    const { t } = useTranslation();
    const { history, failed, refresh } = useDevChannelHistory();

    return (
        <section className="space-y-6">
            <h4 className="text-sm font-bold text-foreground flex items-center gap-2">
                <MessagesSquare className="w-4 h-4 text-primary" /> {t(`${K}.heading`)}
            </h4>
            <p className="text-sm text-muted-foreground">{t(`${K}.intro`)}</p>

            <DevChannelSwitchCard />

            <div className="space-y-4">
                <Button variant="outline" size="sm" onClick={() => void refresh()}>
                    {t(`${K}.refresh`)}
                </Button>
                {failed ? (
                    <p className="text-sm text-destructive">{t(`${K}.history_failed`)}</p>
                ) : (
                    history && (
                        <>
                            {history.set_aside_files > 0 && (
                                <p className="text-sm text-destructive">
                                    {t(`${K}.set_aside`, { count: history.set_aside_files })}
                                </p>
                            )}
                            {/* 讀不出來時清單一定是空的，不顯示「還沒有回報」 */}
                            {history.unreadable ? (
                                <p className="text-sm text-destructive">{t(`${K}.history_unreadable`)}</p>
                            ) : (
                                <>
                                    <DevChannelReports reports={history.reports} />
                                    <DevChannelAnnouncements announcements={history.announcements} />
                                </>
                            )}
                        </>
                    )
                )}
            </div>
        </section>
    );
}
