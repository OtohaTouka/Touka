import { useId, useState } from "react";
import { useTranslation } from "react-i18next";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { cleanFolderPath } from "@/hooks/settings/useLocalOpenRequest";
import type { LocalWorkspaces, WorkspaceRefusal } from "@/hooks/settings/useLocalWorkspace";
import type { LocalFolderView } from "@/lib/types";
import { LocalSoulPicker } from "./LocalSoulPicker";
import { isStopped } from "./local_folder_words";
import { refusalText } from "./local_workspace_words";

const TAB = "settings.local_helper_tab.";
const PREFIX = `${TAB}workspace.`;
const HELP = "text-xs text-muted-foreground";
const ROW = "flex items-start gap-2 text-sm text-foreground";
const PROJECT_CHARS = 200; // 後端的上限

// 由窄到寬
const LEVELS = ["read_only", "writable", "executable"] as const;
type Level = (typeof LEVELS)[number];

function levelOf(folder: LocalFolderView): Level {
    if (folder.executable) return "executable";
    return folder.writable ? "writable" : "read_only";
}

interface LocalWorkspaceDialogProps {
    work: LocalWorkspaces;
    /** 要放寬的那一個；沒有就是新增。 */
    folder?: LocalFolderView;
    /** 從哪個專案的表單新增：小幫手的視窗會寫。 */
    project?: string;
    onClose: () => void;
}

/** 「新增工作區」：表單開著時小幫手斷線或換了版本，按鈕可能不見，表單還在。 */
export function LocalWorkspaceAdd({ work, project }: Pick<LocalWorkspaceDialogProps, "work" | "project">) {
    const { t } = useTranslation();
    const [open, setOpen] = useState(false);
    return (
        <>
            {work.available && (
                <Button variant="outline" size="sm" onClick={() => setOpen(true)}>{t(`${PREFIX}add`)}</Button>
            )}
            {open && <LocalWorkspaceDialog work={work} project={project} onClose={() => setOpen(false)} />}
        </>
    );
}

/**
 * 新增一個工作區，或放寬一個已經開放的（ADR-0384）：選好送到小幫手，人在電腦上按同意才算。
 * 只能放寬；變窄用那一列自己的按鈕。送出去就關，做到哪裡由 ``LocalWorkspaceStatus`` 說。
 */
export function LocalWorkspaceDialog(props: LocalWorkspaceDialogProps) {
    const { t } = useTranslation();
    const [opener] = useState(() => document.activeElement); // 按了哪個按鈕，關掉時焦點還給它
    const { folder, work, onClose } = props;
    const title = folder
        ? t(`${PREFIX}${isStopped(folder) ? "reopen" : "widen"}_label`, { name: folder.name })
        : t(`${PREFIX}add`);
    return (
        // 送出中關掉的話，就看不到沒有送出的原因
        <Dialog open onOpenChange={() => { if (!work.sending) onClose(); }}>
            <DialogContent
                onCloseAutoFocus={(event) => {
                    event.preventDefault();
                    if (opener instanceof HTMLElement) opener.focus();
                }}
                className="bg-card border-border max-h-full w-11/12 max-w-lg space-y-4 overflow-y-auto rounded-3xl border p-6 shadow-2xl"
            >
                <DialogTitle className="text-lg font-bold text-foreground break-words">{title}</DialogTitle>
                <DialogDescription className="text-sm text-muted-foreground">{t(`${PREFIX}help`)}</DialogDescription>
                <WorkspaceForm {...props} />
            </DialogContent>
        </Dialog>
    );
}

/** 沒碰過的跟著現在的走。 */
interface Draft {
    path: string;
    level?: Level;
    network?: boolean;
    python: boolean;
    souls: string[];
}

function WorkspaceForm({ work, folder, project, onClose }: LocalWorkspaceDialogProps) {
    const { t } = useTranslation();
    const id = useId();
    const [draft, setDraft] = useState<Draft>({ path: "", python: true, souls: [] });
    const [refusal, setRefusal] = useState<WorkspaceRefusal | null>(null);
    const change = (next: Partial<Draft>) => {
        setRefusal(null);
        setDraft((now) => ({ ...now, ...next }));
    };

    const now = folder ? levelOf(folder) : "read_only";
    const wider = LEVELS.slice(LEVELS.indexOf(now));
    const level = draft.level && wider.includes(draft.level) ? draft.level : now;
    const runs = level === "executable";
    const starts = runs && !folder?.executable; // 這次才變成可以跑程式
    const online = !!folder?.executable && !!folder.network;
    const stops = !!folder?.executable && !online; // 打開上網會停掉在跑的
    const network = runs && (online || !!draft.network);
    const path = folder ? folder.path : cleanFolderPath(draft.path);
    const same = !!folder && level === now && network === online;

    const submit = async () => {
        const next = await work.send({
            path,
            writable: level !== "read_only",
            executable: runs,
            network,
            python: starts && draft.python,
            adding: !folder,
            souls: draft.souls,
            ...(!folder && project !== undefined && { project: [...project].slice(0, PROJECT_CHARS).join("") }),
        });
        if (next) setRefusal(next);
        else onClose();
    };
    const pick = (souls: string[], give: boolean) =>
        change({ souls: give ? [...draft.souls, ...souls] : draft.souls.filter((one) => !souls.includes(one)) });

    const option = (key: "network" | "python", checked: boolean, locked = false) => (
        <div className="space-y-1">
            <div className={ROW}>
                <Checkbox
                    id={`${id}-${key}`}
                    checked={checked}
                    disabled={locked}
                    aria-describedby={`${id}-${key}-help${key === "network" && stops ? ` ${id}-network-stops` : ""}`}
                    onCheckedChange={(state) => change({ [key]: state === true })}
                />
                <Label htmlFor={`${id}-${key}`}>{t(`${PREFIX}${key}`)}</Label>
            </div>
            <p id={`${id}-${key}-help`} className={HELP}>{t(`${PREFIX}${key}_help`)}</p>
        </div>
    );

    return (
        <>
            {/* 送出中不能改：回來的原因說的是送出的那一份，沒有原因就整張關掉 */}
            <fieldset disabled={work.sending} className="min-w-0 space-y-4">
                {folder ? (
                    <p className="text-xs text-muted-foreground break-all">{folder.path}</p>
                ) : (
                    <div className="space-y-2">
                        <Label htmlFor={`${id}-path`}>{t(`${TAB}open_label`)}</Label>
                        <Input
                            id={`${id}-path`}
                            aria-describedby={`${id}-path-help`}
                            value={draft.path}
                            placeholder={t(`${TAB}open_placeholder`)}
                            onChange={(event) => change({ path: event.target.value })}
                        />
                        <p id={`${id}-path-help`} className={HELP}>{t(`${PREFIX}path_help`)}</p>
                    </div>
                )}
                {wider.length > 1 && (
                    <fieldset className="space-y-2">
                        <legend className="text-sm font-medium text-foreground">{t(`${PREFIX}level_label`)}</legend>
                        {wider.map((one) => (
                            <label key={one} className={ROW}>
                                <input
                                    type="radio"
                                    name={`${id}-level`}
                                    className="mt-1"
                                    checked={level === one}
                                    onChange={() => change({ level: one })}
                                />
                                <span>
                                    {folder && one === now
                                        ? t(`${PREFIX}now`, { level: t(`${TAB}folders_${one}`) })
                                        : t(`${TAB}folders_${one}`)}
                                    <span className={`block ${HELP}`}>{t(`projects.place.way.${one}`)}</span>
                                </span>
                            </label>
                        ))}
                    </fieldset>
                )}
                {/* 一直都在：選了可以跑程式，讀螢幕的軟體才會念新出現的字 */}
                <div aria-live="polite" className="space-y-2">
                    {starts && <p className={HELP}>{t(`${PREFIX}exec_note`)}</p>}
                    {starts && folder && <p className="text-sm text-foreground">{t(`${PREFIX}turn_note`)}</p>}
                </div>
                {runs && option("network", network, online)}
                {stops && (
                    <p id={`${id}-network-stops`} className="text-sm text-foreground">{t(`${PREFIX}network_stops`)}</p>
                )}
                {starts && option("python", draft.python)}
                {folder ? (
                    <p className={HELP}>{t(`${PREFIX}souls_keep`)}</p>
                ) : (
                    <div className="space-y-2">
                        <p className="text-sm font-medium text-foreground">{t(`${PREFIX}souls_label`)}</p>
                        <p id={`${id}-souls-help`} className={HELP}>{t(`${PREFIX}${project === undefined ? "souls_help" : "souls_project"}`)}</p>
                        <LocalSoulPicker
                            label={t(`${PREFIX}souls_label`)}
                            describedBy={`${id}-souls-help`}
                            folder={{ executable: runs }}
                            looks
                            choices={work.choices}
                            picked={draft.souls}
                            onChange={pick}
                        />
                    </div>
                )}
            </fieldset>
            {refusal && <p role="alert" className="text-sm text-destructive">{refusalText(t, refusal)}</p>}
            <p role="status" className="text-sm text-foreground">{work.blocked && t(`${PREFIX}${work.blocked}`)}</p>
            <div className="flex flex-wrap justify-end gap-2">
                <Button variant="outline" size="sm" disabled={work.sending} onClick={onClose}>{t(`${TAB}cancel`)}</Button>
                <Button
                    size="sm"
                    disabled={work.sending || work.blocked !== null || !path || (same && !isStopped(folder))}
                    onClick={() => void submit()}
                >
                    {t(`${PREFIX}${work.sending ? "sending" : "submit"}`)}
                </Button>
            </div>
        </>
    );
}
