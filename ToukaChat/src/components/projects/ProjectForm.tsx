"use client";

import { useCallback, useEffect, useRef, useState } from 'react';
import { useTranslation } from "react-i18next";
import { Loader2, Pencil, Plus } from 'lucide-react';
import { Button } from '@/components/ui/button';
import type { ErrorCode } from '@/lib/error_codes';
import { projectDownloadFailureText } from '@/lib/project_download';
import type { LocalHelperFolders } from '@/hooks/settings/useLocalHelperFolders';
import { useLocalWorkspace } from '@/hooks/settings/useLocalWorkspace';
import { useProjects, type Project, type ProjectSaveResult, type ProjectSpace, type ProjectToSave } from '@/hooks/useProjects';
import { suggestFolder } from '@/lib/new_folder';
import {
    MAX_PROJECT_FOLDERS, placeDraft, placeMissing, placeNotices, placeToSend, withFolder, type PlaceEdit, type PlaceRead,
} from '@/lib/project_place';
import { openFolders } from './computer_folders';
import { FolderWayChoice, NewFolderName, type FolderWay } from './NewFolderField';
import { ProjectComputerField, ProjectPlaceChoice } from './ProjectPlaceField';

export type ProjectFormValues = Omit<ProjectToSave, 'id'>;

/** 被改過了，或要重新選：手上的位置不能再用，要重讀。 */
const isOutdated = (result: ProjectSaveResult) =>
    !result.ok && (result.code === 'PROJECT_PLACE_CHANGED' || result.reason === 'folder_required');

const FIELD_CLASS = "w-full bg-muted border-none rounded-xl p-3 focus:ring-2 ring-primary transition-all text-foreground";
const LABEL_CLASS = "text-xs font-bold uppercase tracking-wider text-muted-foreground";

/**
 * 新增或編輯專案的表單；`request.project` 有值就是編輯，先填好它的內容。`request` 換物件就把焦點移到名稱欄：
 * 表單在清單上方，從下面的卡片按編輯時要捲上來，不然看起來像沒反應。
 * 資料夾在哪裡（Touka 裡或電腦上，ADR-0378）打開時另外讀：讀到之前不能存；`project` 是清單裡最新的那一份。
 */
export function ProjectForm({ request, project, isAdmin, read, onReread, downloading, onDownload, onComputer, onSave, onStale, onCancel }: {
    request: { project?: Project };
    project?: Project;
    isAdmin: boolean;
    /** 小幫手的名單；`null` 是不能問。 */
    read: LocalHelperFolders | null;
    /** 馬上再問一次小幫手的名單。 */
    onReread: () => void;
    /** 正在打包哪個專案（同時只做一個）。 */
    downloading: string | null;
    onDownload: (project: Project) => void;
    /** 現在選的是不是「我的電腦上」：是的時候才問小幫手。 */
    onComputer: (chosen: boolean) => void;
    /** `folder`：要新建的資料夾名稱；沒有就是登記現成的。 */
    onSave: (values: ProjectFormValues, folder?: string) => Promise<ProjectSaveResult>;
    /** 手上的專案清單舊了，重抓好才繼續。 */
    onStale: () => Promise<void>;
    onCancel: () => void;
}) {
    const { t } = useTranslation();
    const nameRef = useRef<HTMLInputElement>(null);
    const rootRef = useRef<HTMLInputElement>(null);
    const folderRef = useRef<HTMLInputElement>(null);
    const { fetchProjectSpace, fetchProjectPlace } = useProjects();
    const newFolderRef = useRef<HTMLInputElement>(null);
    const [here, setHere] = useState<ProjectSpace | null>(null);
    const space = here?.space ?? null;
    const [found, setFound] = useState<PlaceRead | null>(null);
    const [edit, setEdit] = useState<PlaceEdit>({});
    const [missing, setMissing] = useState<ReturnType<typeof placeMissing>>(null);
    const projectId = project?.id;
    // 專用空間登記前要清資料夾的工具暫存，最長 60 秒：存完之前不能再按一次
    const [isSaving, setIsSaving] = useState(false);
    const [typed, setTyped] = useState<{ name?: string; description?: string }>({}); // 沒打過的跟著清單，不寫回舊的
    const form = { name: project?.name ?? '', description: project?.description ?? '', ...typed };

    const draft = placeDraft(project, found, edit, isAdmin);
    const known = !project || (found !== null && found.kind !== 'gone' && found.kind !== 'failed');
    const notices = known ? placeNotices(project, found, draft) : [];
    const place = found?.kind === 'mine' ? found.place : null;
    const refused = place?.leaving?.no_download;
    const says = { // 提醒裡要填的：哪些靈魂的形象、為什麼不能下載、自己去哪裡複製
        souls: place?.leaving?.avatar_of.join(', '),
        why: refused && projectDownloadFailureText(t, { code: refused.code as ErrorCode, reason: refused.reason ?? undefined }),
        root: place?.touka_root,
    };
    const onTouka = known && draft.ask !== 'nothing' && draft.to === 'touka';
    // 建一個新資料夾（ADR-0397）：只有新增時；能建就預設建，打過路徑的不把字收掉
    const newFolder = !project && onTouka ? here?.newFolder : null;
    const [way, setWay] = useState<FolderWay>('make');
    const [typedFolder, setTypedFolder] = useState<string>();
    const folder = newFolder?.available && way === 'make' ? typedFolder ?? suggestFolder(form.name) : undefined;
    const onPc = known && draft.ask !== 'nothing' && draft.to === 'computer';
    useEffect(() => { onComputer(onPc); return () => onComputer(false); }, [onPc, onComputer]);
    const change = (next: PlaceEdit) => {
        setMissing(null);
        setEdit(current => ({ ...current, ...next }));
    };

    // 從這裡新增的工作區（ADR-0384）：開放好了自動勾一次，人取消了不勾回去；存檔中先不勾，這次存的沒有它
    const work = useLocalWorkspace(read, onReread);
    const [handled, setHandled] = useState<string | null>(null);
    const added = work.own?.state === 'done' ? openFolders(read)?.find((one) => one.id === work.own?.id) : undefined;
    const ticked = draft.folders.some((one) => one.key === work.own?.id);
    if (onPc && !isSaving && work.own && added && handled !== work.own.ticket) {
        setHandled(work.own.ticket);
        if (!ticked && draft.folders.length < MAX_PROJECT_FOLDERS) change(withFolder(draft, { key: added.id, name: added.name }, true));
    }

    const readPlace = useCallback(async () => {
        if (!projectId) return;
        setFound(null);
        const [place] = await Promise.all([fetchProjectPlace(projectId), onStale()]);
        setEdit({});
        setFound(place);
    }, [projectId, fetchProjectPlace, onStale]);

    // eslint-disable-next-line react-hooks/set-state-in-effect -- 打開時讀一次資料夾在哪裡（非同步）
    useEffect(() => { void readPlace(); }, [readPlace]);

    useEffect(() => { nameRef.current?.focus(); }, [request]);

    useEffect(() => {
        let shown = true;
        fetchProjectSpace().then(found => { if (shown) setHere(found); });
        return () => { shown = false; };
    }, [fetchProjectSpace]);

    const save = async () => {
        const lacking = placeMissing(form.name, draft, folder);
        setMissing(lacking);
        if (lacking) {
            ({ name: nameRef, root: rootRef, folder: newFolderRef, folders: folderRef })[lacking].current?.focus();
            return;
        }
        setIsSaving(true);
        try {
            const result = await onSave({ ...form, ...placeToSend(found, draft) }, folder?.trim());
            if (!isOutdated(result)) return;
            await readPlace();
        } finally {
            setIsSaving(false);
        }
    };
    const lacks = (field: typeof missing) => (missing === field ? t(`projects.place.missing.${field}`) : null);

    const Icon = project ? Pencil : Plus;
    return (
        <div className="mb-8 p-6 bg-card rounded-2xl border border-primary/20 shadow-xl animate-in fade-in slide-in-from-top-4 duration-300">
            <h3 className="text-lg font-bold mb-4 flex items-center gap-2">
                <Icon className="text-primary" size={20} />{' '}
                {t(project ? 'projects.projects_view.edit_form_title' : 'projects.projects_view.create_form_title')}
            </h3>
            {known && draft.ask === 'both' && <ProjectPlaceChoice draft={draft} onChange={change} />}
            {newFolder?.available && (
                <FolderWayChoice way={way} onChange={next => { setMissing(null); setWay(next); }} legendClass={LABEL_CLASS} />
            )}
            <div className="grid grid-cols-1 md:grid-cols-2 gap-4 mb-4">
                <div className="space-y-2">
                    <label htmlFor="project-name" className={LABEL_CLASS}>{t('projects.projects_view.field_name_label')}</label>
                    <input
                        id="project-name"
                        ref={nameRef}
                        className={`${FIELD_CLASS} scroll-mt-28`}
                        placeholder={t('projects.projects_view.field_name_placeholder')}
                        value={form.name}
                        onChange={e => { setMissing(null); setTyped({...typed, name: e.target.value}); }}
                    />
                    {lacks('name') && <p role="alert" className="text-sm text-destructive">{lacks('name')}</p>}
                </div>
                {folder !== undefined && (
                    <NewFolderName
                        value={folder}
                        onChange={next => { setMissing(null); setTypedFolder(next); }}
                        space={space}
                        missing={lacks('folder')}
                        focusRef={newFolderRef}
                        labelClass={LABEL_CLASS}
                        fieldClass={FIELD_CLASS}
                    />
                )}
                {onTouka && folder === undefined && <div className="space-y-2 min-w-0">
                    <label htmlFor="project-root" className={LABEL_CLASS}>{t('projects.projects_view.field_root_path_label')}</label>
                    <input
                        id="project-root"
                        ref={rootRef}
                        aria-describedby="project-root-help project-notices"
                        className={FIELD_CLASS}
                        placeholder={space
                            ? t('projects.projects_view.field_root_path_example', { path: `${space}/MyApp` })
                            : t('projects.projects_view.field_root_path_placeholder')}
                        value={draft.root}
                        onChange={e => { setWay('existing'); change({ root: e.target.value }); }}
                    />
                    {lacks('root') && <p role="alert" className="text-sm text-destructive">{lacks('root')}</p>}
                    <div id="project-root-help" className="space-y-2 text-xs leading-relaxed break-words">
                        {draft.lost && <p className="text-foreground">{t('projects.place.lost')}</p>}
                        {newFolder?.reason && <p className="text-foreground">{t(`projects.new_folder.reasons.${newFolder.reason}`)}</p>}
                        {space && (
                            <p className="text-muted-foreground">
                                {t('projects.projects_view.project_space_hint', { space })}
                            </p>
                        )}
                    </div>
                </div>}
            </div>
            {!known && (
                <div className="mb-4 flex items-center gap-3 text-sm text-foreground" role="status">
                    <p>{t(`projects.place.${found?.kind === 'failed' ? 'reasons.place_unknown' : found ? 'gone' : 'reading'}`)}</p>
                    {found?.kind === 'failed' && (
                        <Button variant="outline" size="sm" onClick={() => void readPlace()}>{t('projects.place.read_again')}</Button>
                    )}
                </div>
            )}
            {known && draft.ask === 'nothing' && <p className="mb-4 text-sm text-foreground">{t('projects.place.reasons.not_your_project')}</p>}
            {onPc && (
                <ProjectComputerField
                    draft={draft}
                    before={place?.folders ?? []}
                    read={read}
                    work={work}
                    name={form.name.trim() || t('projects.place.new_name')}
                    missing={lacks('folders')}
                    focusRef={folderRef}
                    onChange={change}
                />
            )}
            <div id="project-notices" aria-live="polite" className="mb-4 space-y-2 text-xs leading-relaxed text-foreground">
                {notices.map((notice) => <p key={notice}>{t(`projects.place.notice.${notice}`, says)}</p>)}
            </div>
            {project && notices.includes('download_first') && (
                <Button variant="outline" size="sm" className="mb-4" disabled={downloading !== null} onClick={() => onDownload(project)}>
                    {t(`projects.projects_view.${downloading === project.id ? 'download_in_progress' : 'download_button'}`)}
                </Button>
            )}
            <div className="space-y-2 mb-6">
                <label htmlFor="project-description" className={LABEL_CLASS}>{t('projects.projects_view.field_description_label')}</label>
                <textarea
                    id="project-description"
                    className={`${FIELD_CLASS} h-28`}
                    placeholder={t('projects.projects_view.field_description_placeholder')}
                    value={form.description}
                    onChange={e => setTyped({...typed, description: e.target.value})}
                />
            </div>
            <div className="flex justify-end gap-3">
                <Button variant="ghost" onClick={onCancel} disabled={isSaving} className="rounded-xl font-bold">{t('projects.projects_view.cancel_button')}</Button>
                <Button onClick={save} disabled={isSaving || !known} className="rounded-xl px-8 font-bold">
                    {isSaving && <Loader2 className="w-4 h-4 animate-spin" aria-hidden="true" />}
                    {t('projects.projects_view.save_button')}
                </Button>
            </div>
        </div>
    );
}
