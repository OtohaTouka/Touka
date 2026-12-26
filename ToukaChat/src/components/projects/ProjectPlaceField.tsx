"use client";

import type { RefObject } from 'react';
import { useTranslation } from "react-i18next";
import { LocalWorkspaceAdd } from '@/components/settings/tabs/LocalWorkspaceDialog';
import { LocalWorkspaceStatus } from '@/components/settings/tabs/LocalWorkspaceStatus';
import type { LocalHelperFolders } from '@/hooks/settings/useLocalHelperFolders';
import type { LocalWorkspaces } from '@/hooks/settings/useLocalWorkspace';
import { MAX_PROJECT_FOLDERS, withFolder, type PlaceDraft, type PlaceEdit } from '@/lib/project_place';
import type { ProjectFolder } from '@/lib/types';
import { HelperSettingsLink } from './HelperSettingsLink';
import { helperNotice, openFolders, shownFolders, wayOf, type ShownFolder } from './computer_folders';

const LABEL_CLASS = "text-xs font-bold uppercase tracking-wider text-muted-foreground";
const NOTE_CLASS = "text-xs leading-relaxed text-muted-foreground";
const ROW_CLASS = "flex items-start gap-2 text-sm text-foreground";
const PLACES = ['touka', 'computer'] as const;

interface PlaceFieldProps {
    draft: PlaceDraft;
    /** 原本選了的：取消之後還看得到，存之前可以勾回來。 */
    before: ProjectFolder[];
    /** 小幫手的名單；`null` 是不能問（不是管理員）。 */
    read: LocalHelperFolders | null;
    /** 從這張表單新增工作區（ADR-0383）。 */
    work: LocalWorkspaces;
    /** 專案的名稱：小幫手的視窗會寫是哪個專案要用。 */
    name: string;
    /** 還缺的那一樣要說的話；存的時候才有。 */
    missing: string | null;
    /** 缺的時候焦點要到的地方。 */
    focusRef: RefObject<HTMLInputElement | null>;
    onChange: (edit: PlaceEdit) => void;
}

/** 專案表單的「資料夾在」：Touka 裡或我的電腦上（ADR-0378）；路徑那一欄在 `ProjectForm`。 */
export function ProjectPlaceChoice({ draft, onChange }: Pick<PlaceFieldProps, 'draft' | 'onChange'>) {
    const { t } = useTranslation();
    return (
        <fieldset className="mb-4 space-y-2">
            <legend className={LABEL_CLASS}>{t('projects.place.where_label')}</legend>
            {PLACES.map((where) => (
                <label key={where} className={ROW_CLASS}>
                    <input
                        type="radio"
                        name="project-where"
                        className="mt-1"
                        checked={draft.to === where}
                        disabled={where === 'computer' && draft.notMine !== null}
                        onChange={() => onChange({ to: where })}
                    />
                    <span>
                        {t(`projects.place.${where}`)}
                        {where === 'computer' && draft.notMine && (
                            <span className={`block ${NOTE_CLASS}`}>{t(`projects.place.reasons.${draft.notMine === 'theirs' ? 'not_your_project' : 'project_has_no_owner'}`)}</span>
                        )}
                    </span>
                </label>
            ))}
        </fieldset>
    );
}

/** 勾這個專案用哪些開放的資料夾、哪一個是主要的。 */
export function ProjectComputerField({ draft, before, read, work, name, missing, focusRef, onChange }: PlaceFieldProps) {
    const { t } = useTranslation();
    const open = openFolders(read);
    const chosen = new Set(draft.folders.map((one) => one.key));
    const listed = new Set((open ?? []).map((one) => one.id));
    const others = [...before, ...draft.folders].filter(
        (one, index, all) => !listed.has(one.key) && all.findIndex((other) => other.key === one.key) === index,
    );
    const rows: ShownFolder[] = [
        ...(open ?? []).map((one) => ({ key: one.id, name: one.name, way: wayOf(one) })),
        ...shownFolders(others, read),
    ];
    const full = chosen.size >= MAX_PROJECT_FOLDERS;
    const notice = helperNotice(read);
    const omitted = open && read?.kind === 'loaded' ? read.data.omitted : 0;
    const own = work.own?.state;
    const next = own === 'asking' || own === 'checking' ? 'waiting'
        : own === 'done' || own === 'unsure' ? (chosen.has(work.own?.id ?? '') ? 'ticked' : 'not_ticked') : null;
    const pickMain = draft.folders.length > 1 || (draft.folders.length === 1 && !draft.main);

    return (
        <div className="space-y-4 mb-4">
            <fieldset className="space-y-2" aria-describedby="project-folders-help">
                <legend className={LABEL_CLASS}>{t('projects.place.folders_label')}</legend>
                {notice && <p className="text-sm text-foreground">{t(notice)}</p>}
                {omitted > 0 ? <p className="text-sm text-foreground">{t('settings.local_helper_tab.folders_omitted', { count: omitted })}</p>
                    : open && rows.length === 0 && <p className="text-sm text-foreground">{t('projects.place.nothing_open')}</p>}
                {rows.map((folder, index) => (
                    <label key={folder.key} className={ROW_CLASS}>
                        <input
                            ref={index === 0 ? focusRef : undefined}
                            type="checkbox"
                            className="mt-1"
                            checked={chosen.has(folder.key)}
                            disabled={full && !chosen.has(folder.key)}
                            onChange={(e) => onChange(withFolder(draft, { key: folder.key, name: folder.name }, e.target.checked))}
                        />
                        <span className="min-w-0 break-words">
                            {folder.name}
                            {folder.way && <span className={`block ${NOTE_CLASS}`}>{t(`projects.place.way.${folder.way}`)}</span>}
                        </span>
                    </label>
                ))}
                {missing && <p role="alert" className="text-sm text-destructive">{missing}</p>}
                {full && <p className={NOTE_CLASS}>{t('projects.place.limit', { max: MAX_PROJECT_FOLDERS })}</p>}
                <LocalWorkspaceAdd work={work} project={name} />
                <LocalWorkspaceStatus progress={work.own}>
                    {next && <p>{t(`projects.place.added.${next}`, { max: MAX_PROJECT_FOLDERS })}</p>}
                </LocalWorkspaceStatus>
                <p id="project-folders-help" className={`${NOTE_CLASS} whitespace-pre-line`}>{t('projects.place.folders_help')}</p>
                <HelperSettingsLink />
            </fieldset>
            {pickMain && (
                <fieldset className="space-y-2" aria-describedby="project-main-help">
                    <legend className={LABEL_CLASS}>{t('projects.place.main_label')}</legend>
                    {shownFolders(draft.folders, read).map((folder) => (
                        <label key={folder.key} className={ROW_CLASS}>
                            <input
                                type="radio"
                                name="project-main"
                                className="mt-1"
                                checked={draft.main === folder.key}
                                onChange={() => onChange({ main: folder.key })}
                            />
                            <span className="min-w-0 break-words">{folder.name}</span>
                        </label>
                    ))}
                    <p id="project-main-help" className={NOTE_CLASS}>
                        {t(draft.main ? 'projects.place.main_help' : 'projects.place.main_none')}
                    </p>
                </fieldset>
            )}
        </div>
    );
}
