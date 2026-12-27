import { useTranslation } from "react-i18next";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import type { LocalFolderView, LocalSoulChoice } from "@/lib/types";
import { lackOf } from "./local_folder_words";

const PREFIX = "settings.local_helper_tab.souls.";

interface LocalSoulPickerProps {
    label: string;
    describedBy?: string;
    /** 要用的資料夾能不能跑程式：能力沒勾的靈魂要說會怎樣。 */
    folder: Pick<LocalFolderView, "executable">;
    /** 小幫手 0.19.0 起，看得到可以跑程式的資料夾（ADR-0353）。 */
    looks: boolean;
    choices: LocalSoulChoice[];
    picked: string[];
    pending?: boolean;
    onChange: (souls: string[], give: boolean) => void;
}

/** 勾靈魂的清單（ADR-0376）：還有別的擁有者的勾不起來；勾過、但已經不在了的只能拿掉。 */
export function LocalSoulPicker({ label, describedBy, folder, looks, choices, picked, pending = false, onChange }: LocalSoulPickerProps) {
    const { t } = useTranslation();
    const gone = picked.filter((id) => !choices.some((soul) => soul.id === id));
    const rest = choices.filter((soul) => !soul.shared && !picked.includes(soul.id)).map((soul) => soul.id);

    const note = (soul: LocalSoulChoice) => {
        if (gone.includes(soul.id)) return t(`${PREFIX}gone`);
        if (soul.shared) return t(`${PREFIX}shared`);
        const lack = lackOf(folder, soul.missing_tools, looks);
        return lack && t(`${PREFIX}${lack.key}`, { tool: lack.tool });
    };

    return (
        <div role="group" aria-label={label} aria-describedby={describedBy} className="space-y-2">
            {[...choices, ...gone.map((id): LocalSoulChoice => ({ id, shared: true }))].map((soul) => (
                <label key={soul.id} className="flex items-start gap-2 text-sm text-foreground">
                    <Checkbox
                        checked={picked.includes(soul.id)}
                        disabled={soul.shared && !picked.includes(soul.id)}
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
    );
}
