import type { ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import type { SlidingWindowConfig } from "@/lib/types";

const [LEAST, MOST] = [2_000, 10_000]; // 和後端 SlidingWindowConfig.notes_in_view_chars 的範圍一樣
type Keys = "notes_in_view_enabled" | "notes_in_view_chars";

interface Props {
    inUse: { enabled?: boolean; chars?: number }; // 現在真正在用的；讀不到設定時兩個都沒有值
    draft: Pick<SlidingWindowConfig, Keys>;
    onChange: <K extends Keys>(key: K, value: SlidingWindowConfig[K]) => void;
}

/** 把靈魂記下的事放在它眼前（ADR-0402）：開關，和兩份合計最多幾個字；離開數字框時拉回範圍內。 */
export function NotesInViewSettings({ inUse, draft, onChange }: Props) {
    const { t } = useTranslation();
    const enabled = draft.notes_in_view_enabled ?? inUse.enabled ?? false;
    const chars = draft.notes_in_view_chars ?? inUse.chars ?? NaN;
    const tidy = () => {
        const kept = Math.min(MOST, Math.max(LEAST, Math.round(chars) || (inUse.chars ?? LEAST)));
        if (kept !== chars) onChange("notes_in_view_chars", kept);
    };
    const row = (name: string, control: (label: string) => ReactNode) => {
        const label = t(`settings.sliding_window_tab.${name}_label`);
        return (
            <div className="flex items-center justify-between gap-4">
                <div className="min-w-0 space-y-0.5">
                    <p className="text-sm font-medium text-foreground">{label}</p>
                    <p className="text-xs text-muted-foreground">{t(`settings.sliding_window_tab.${name}_hint`)}</p>
                </div>
                {control(label)}
            </div>
        );
    };

    return (
        <div className="space-y-3 rounded-lg border border-border p-4">
            {row("notes", (label) => (
                <Switch checked={enabled} disabled={inUse.enabled === undefined} aria-label={label}
                    onCheckedChange={(on) => onChange("notes_in_view_enabled", on)} />
            ))}
            {row("notes_chars", (label) => (
                <Input type="number" min={LEAST} max={MOST} step={500} className="w-28 shrink-0" aria-label={label}
                    value={Number.isNaN(chars) ? "" : chars} disabled={!enabled} onBlur={tidy}
                    onChange={(e) => onChange("notes_in_view_chars", e.target.valueAsNumber)} />
            ))}
        </div>
    );
}
