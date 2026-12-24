import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { useLocalFolderSouls, type SoulsOutcome } from "@/hooks/settings/useLocalFolderSouls";
import { errorMsg } from "@/lib/error_handler";
import type { LocalFolderView, LocalSoulChoice } from "@/lib/types";

const PREFIX = "settings.local_helper_tab.souls.";

/** 給或拿掉靈魂之後要說的話；沒有問題就不說。 */
export function LocalSoulsNotice({ outcome }: { outcome: SoulsOutcome | null }) {
    const { t } = useTranslation();
    if (outcome === null || (outcome.kind === "done" && outcome.stillStopping === 0)) return null;
    const text =
        outcome.kind === "refused"
            ? errorMsg(outcome.code)
            : outcome.kind === "failed"
              ? t(`${PREFIX}unknown`)
              : t(`${PREFIX}still_stopping`, { count: outcome.stillStopping });
    return <p className="text-sm text-foreground">{text}</p>;
}

interface LocalFolderSoulsProps {
    folder: LocalFolderView;
    choices: LocalSoulChoice[];
    /** 送出過了（成不成都算），要重讀名單。 */
    onChanged: () => void;
}

/**
 * 一個資料夾給哪些靈魂用（ADR-0378）。沒選就誰都不能用；勾或取消馬上生效。
 * 能不能用由 Touka 每次執行時再查，這裡只是讓人改名單。
 */
export function LocalFolderSouls({ folder, choices, onChanged }: LocalFolderSoulsProps) {
    const { t } = useTranslation();
    const [open, setOpen] = useState(false);
    const { pending, outcome, change } = useLocalFolderSouls();
    const picked = new Set(folder.souls);
    const tool = folder.executable ? "local_terminal" : "local_files";
    const rest = choices.filter((soul) => !soul.shared && !picked.has(soul.id)).map((soul) => soul.id);

    const set = async (souls: string[], give: boolean) => {
        await change(folder.id, souls, give);
        onChanged();
    };

    const note = (soul: LocalSoulChoice) => {
        if (soul.shared) return t(`${PREFIX}shared`);
        return soul.missing_tools?.includes(tool) ? t(`${PREFIX}missing_tool`, { tool }) : null;
    };

    return (
        <div className="space-y-2">
            <p className={folder.souls.length ? "text-xs text-muted-foreground" : "text-xs text-destructive"}>
                {folder.souls.length ? t(`${PREFIX}picked`, { names: folder.souls.join("、") }) : t(`${PREFIX}none`)}
            </p>
            <Button
                variant="outline"
                size="sm"
                aria-expanded={open}
                aria-label={t(`${PREFIX}${open ? "close_label" : "pick_label"}`, { name: folder.name })}
                onClick={() => setOpen(!open)}
            >
                {t(`${PREFIX}${open ? "close" : "pick"}`)}
            </Button>
            {open && (
                <div className="space-y-2">
                    {choices.map((soul) => (
                        <label key={soul.id} className="flex items-start gap-2 text-sm text-foreground">
                            <Checkbox
                                checked={picked.has(soul.id)}
                                disabled={pending || (soul.shared && !picked.has(soul.id))}
                                onCheckedChange={(state) => void set([soul.id], state === true)}
                            />
                            <span>
                                {soul.id}
                                {note(soul) && <span className="text-xs text-muted-foreground"> {note(soul)}</span>}
                            </span>
                        </label>
                    ))}
                    <Button variant="outline" size="sm" disabled={pending || !rest.length} onClick={() => void set(rest, true)}>
                        {t(`${PREFIX}all`)}
                    </Button>
                </div>
            )}
            {!pending && <LocalSoulsNotice outcome={outcome} />}
        </div>
    );
}
