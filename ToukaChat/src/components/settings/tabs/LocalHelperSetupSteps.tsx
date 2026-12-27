import { useTranslation } from "react-i18next";

const PREFIX = "settings.local_helper_tab.steps.";
const STEPS = ["lease", "folder", "approval", "soul"] as const;

interface LocalHelperSetupStepsProps {
    /** 看得到做完了沒有的只有前兩步。 */
    done: { lease: boolean; folder: boolean };
}

/** 裝好小幫手之後，要讓靈魂在電腦上跑程式還要做的四步（ADR-0353 PR 7b）。 */
export function LocalHelperSetupSteps({ done }: LocalHelperSetupStepsProps) {
    const { t } = useTranslation();
    const ticked: Partial<Record<(typeof STEPS)[number], boolean>> = done;
    return (
        <div className="space-y-2">
            <p className="text-sm font-bold text-foreground">{t(`${PREFIX}title`)}</p>
            <ol className="list-decimal pl-5 space-y-1 text-xs text-muted-foreground">
                {STEPS.map((step) => (
                    <li key={step}>
                        {ticked[step] && <span className="text-status-success">{t(`${PREFIX}done`)}</span>}
                        {t(`${PREFIX}${step}`)}
                    </li>
                ))}
            </ol>
        </div>
    );
}
