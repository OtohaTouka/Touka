import { useId, useRef } from "react";
import { useTranslation } from "react-i18next";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { cleanFolderPath } from "@/hooks/settings/useLocalOpenRequest";

const TAB = "settings.local_helper_tab.";
const PREFIX = `${TAB}workspace.`;
const HELP = "text-xs text-muted-foreground";
// 只是少跑一趟：真正的規則在小幫手
const BAD_NAME = /[<>:"/\\|?*]|\.$/;

/** 新增工作區時填的「哪個資料夾」。`place` 沒選過是 `undefined`。 */
export interface WorkspacePlaceDraft {
    place?: "new" | "there";
    parent: string;
    name: string;
    path: string;
}

/** 去掉引號與結尾的斜線，才接得上名稱。 */
const parentOf = (raw: string) => cleanFolderPath(raw).replace(/[\\/]+$/, "");

/** 要不要請小幫手建（ADR-0398），與完整路徑；空字串是還不能送。 */
export function placeOf(draft: WorkspacePlaceDraft, creates: boolean): { create: boolean; path: string } {
    if (!creates || draft.place === "there") return { create: false, path: cleanFolderPath(draft.path) };
    const parent = parentOf(draft.parent);
    const name = draft.name.trim();
    return { create: true, path: parent && name && !BAD_NAME.test(name) ? `${parent}\\${name}` : "" };
}

interface LocalWorkspacePlaceProps {
    draft: WorkspacePlaceDraft;
    /** 這一版小幫手會不會建；不會的只有路徑格。 */
    creates: boolean;
    /** 已開放資料夾的旁邊。 */
    places: string[];
    onChange: (next: Partial<WorkspacePlaceDraft>) => void;
}

/** 「哪個資料夾」：請小幫手建一個新的，或用已經有的。 */
export function LocalWorkspacePlace({ draft, creates, places, onChange }: LocalWorkspacePlaceProps) {
    const { t } = useTranslation();
    const id = useId();
    const parentField = useRef<HTMLInputElement>(null);
    const fresh = placeOf(draft, creates).create;
    const near = places.filter((place) => parentOf(place).toLowerCase() !== parentOf(draft.parent).toLowerCase());
    const wrong = BAD_NAME.test(draft.name.trim());

    const there = (
        <div className="space-y-2">
            <Label htmlFor={`${id}-path`}>{t(`${TAB}open_label`)}</Label>
            <Input
                id={`${id}-path`}
                aria-describedby={`${id}-path-help`}
                value={draft.path}
                placeholder={t(`${TAB}open_placeholder`)}
                // 記下是「已經有的」：小幫手剛好更新、換成有選項的表單時，打到一半的格子還在
                onChange={(event) => onChange({ path: event.target.value, place: "there" })}
            />
            <p id={`${id}-path-help`} className={HELP}>{t(`${PREFIX}path_help`)}</p>
        </div>
    );
    if (!creates) return there;

    return (
        <div className="space-y-4">
            <fieldset className="space-y-2">
                <legend className="text-sm font-medium text-foreground">{t(`${PREFIX}place_label`)}</legend>
                {(["new", "there"] as const).map((one) => (
                    <label key={one} className="flex items-start gap-2 text-sm text-foreground">
                        <input
                            type="radio"
                            name={`${id}-place`}
                            className="mt-1"
                            checked={fresh === (one === "new")}
                            onChange={() => onChange({ place: one })}
                        />
                        <span>
                            {t(`${PREFIX}place_${one}`)}
                            {one === "new" && <span className={`block ${HELP}`}>{t(`${PREFIX}place_new_help`)}</span>}
                        </span>
                    </label>
                ))}
            </fieldset>
            {!fresh ? there : (
                <>
                    <div className="space-y-2">
                        <Label htmlFor={`${id}-parent`}>{t(`${PREFIX}parent_label`)}</Label>
                        <Input
                            ref={parentField}
                            id={`${id}-parent`}
                            aria-describedby={`${id}-parent-help`}
                            value={draft.parent}
                            onChange={(event) => onChange({ parent: event.target.value })}
                        />
                        <p id={`${id}-parent-help`} className={HELP}>{t(`${PREFIX}parent_help`)}</p>
                        {near.length > 0 && (
                            <div className="flex flex-wrap items-center gap-2">
                                <span className={HELP}>{t(`${PREFIX}parent_near`)}</span>
                                {near.map((place) => (
                                    <Button
                                        key={place}
                                        type="button"
                                        variant="outline"
                                        size="sm"
                                        className="h-auto max-w-full whitespace-normal break-all text-left"
                                        onClick={() => {
                                            onChange({ parent: place });
                                            // 按了這顆就不見了：游標放到填好的那一格，不要跑掉
                                            parentField.current?.focus();
                                        }}
                                    >
                                        {place}
                                    </Button>
                                ))}
                            </div>
                        )}
                    </div>
                    <div className="space-y-2">
                        <Label htmlFor={`${id}-name`}>{t(`${PREFIX}name_label`)}</Label>
                        <Input
                            id={`${id}-name`}
                            aria-invalid={wrong}
                            aria-describedby={`${id}-name-help`}
                            value={draft.name}
                            onChange={(event) => onChange({ name: event.target.value })}
                        />
                        <p id={`${id}-name-help`} role="status" className="text-xs text-destructive">{wrong && t(`${PREFIX}name_bad`)}</p>
                    </div>
                    <p className={HELP}>{t(`${PREFIX}new_level`)}</p>
                </>
            )}
        </div>
    );
}
