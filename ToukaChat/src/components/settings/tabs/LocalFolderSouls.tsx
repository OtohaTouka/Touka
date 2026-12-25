import { useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import type { SoulsOutcome } from "@/hooks/settings/useLocalFolderSouls";
import { errorMsg } from "@/lib/error_handler";
import type { LocalFolderView, LocalSoulChoice } from "@/lib/types";
import { toolFor, whoMayUse } from "./local_folder_words";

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
    const picked = new Set(folder.souls);
    const tool = toolFor(folder);
    const rest = choices.filter((soul) => !soul.shared && !picked.has(soul.id)).map((soul) => soul.id);

    // 名單上有、但這個靈魂已經不在了：只能拿掉
    const gone = folder.souls.filter((id) => !choices.some((soul) => soul.id === id));
    const label = t(`${PREFIX}pick_label`, { name: folder.name });

    const note = (soul: LocalSoulChoice) => {
        if (gone.includes(soul.id)) return t(`${PREFIX}gone`);
        if (soul.shared) return t(`${PREFIX}shared`);
        return soul.missing_tools?.includes(tool) ? t(`${PREFIX}missing_tool`, { tool }) : null;
    };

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
                <div role="group" aria-label={label} className="space-y-2">
                    {[...choices, ...gone.map((id): LocalSoulChoice => ({ id, shared: true }))].map((soul) => (
                        <label key={soul.id} className="flex items-start gap-2 text-sm text-foreground">
                            <Checkbox
                                checked={picked.has(soul.id)}
                                disabled={soul.shared && !picked.has(soul.id)}
                                // 送出中只擋按下去：停用的話鍵盤焦點會不見
                                aria-disabled={pending}
                                className={pending ? "opacity-50" : undefined}
                                onCheckedChange={(state) => { if (!pending) onChange([soul.id], state === true); }}
                            />
                            <span>
                                {soul.id}
                                {note(soul) && <span className="text-xs text-muted-foreground"> {note(soul)}</span>}
                            </span>
                        </label>
                    ))}
                    <Button variant="outline" size="sm" disabled={pending || !rest.length} onClick={() => onChange(rest, true)}>
                        {t(`${PREFIX}all`)}
                    </Button>
                </div>
            )}
            {children}
        </div>
    );
}
