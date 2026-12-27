import { useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { Button } from "@/components/ui/button";
import type { SoulsOutcome } from "@/hooks/settings/useLocalFolderSouls";
import { errorMsg } from "@/lib/error_handler";
import type { LocalFolderView, LocalSoulChoice } from "@/lib/types";
import { LocalSoulPicker } from "./LocalSoulPicker";
import { whoMayUse } from "./local_folder_words";

const PREFIX = "settings.local_helper_tab.souls.";

/** 給或拿掉靈魂之後要說的話；沒有問題就不說。``also`` 接在後面。 */
export function LocalSoulsNotice({ outcome, also = "" }: { outcome: SoulsOutcome | null; also?: string }) {
    const { t } = useTranslation();
    const text = () => {
        if (outcome === null) return "";
        if (outcome.kind === "refused") return errorMsg(outcome.code);
        if (outcome.kind === "failed") return t(`${PREFIX}unknown`);
        if (outcome.stillStopping) return t(`${PREFIX}still_stopping`, { count: outcome.stillStopping });
        return outcome.unseen ? t(`${PREFIX}unseen`) : "";
    };
    // 一直都在，裡面的字變了讀螢幕的軟體才會念
    return <p role="status" className="text-sm text-foreground">{[text(), also].filter(Boolean).join(" ")}</p>;
}

interface LocalFolderSoulsProps {
    folder: LocalFolderView;
    choices: LocalSoulChoice[];
    /** 小幫手 0.19.0 起，看得到可以跑程式的資料夾（ADR-0353）。 */
    looks: boolean;
    projectsUnread: boolean;
    soulsUnreadable: boolean;
    pending: boolean;
    onChange: (souls: string[], give: boolean) => void;
    /** 最近一次改它的結果。 */
    children?: ReactNode;
}

/**
 * 一個資料夾給哪些靈魂用（ADR-0376）。沒選的只有在用它的專案裡能用（ADR-0378）；勾或取消馬上生效。
 * 能不能用由 Touka 每次執行時再查，這裡只是讓人改名單。
 */
export function LocalFolderSouls(props: LocalFolderSoulsProps) {
    const { folder, choices, pending, onChange, children } = props;
    const { t } = useTranslation();
    const [open, setOpen] = useState(false);
    const label = t(`${PREFIX}pick_label`, { name: folder.name });

    return (
        <div className="space-y-2">
            {whoMayUse(t, folder, { souls: props.soulsUnreadable, projects: props.projectsUnread }).map(({ text, nobody }) => (
                <p key={text} className={nobody ? "text-xs text-destructive" : "text-xs text-muted-foreground"}>{text}</p>
            ))}
            <Button
                variant="outline"
                size="sm"
                aria-expanded={open}
                aria-label={open ? t(`${PREFIX}close_label`, { name: folder.name }) : label}
                onClick={() => setOpen(!open)}
            >
                {t(`${PREFIX}${open ? "close" : "pick"}`)}
            </Button>
            {open && (
                <LocalSoulPicker
                    label={label}
                    folder={folder}
                    looks={props.looks}
                    choices={choices}
                    picked={folder.souls}
                    pending={pending}
                    onChange={onChange}
                />
            )}
            {children}
        </div>
    );
}
