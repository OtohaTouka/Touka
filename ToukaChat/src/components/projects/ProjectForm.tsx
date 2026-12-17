"use client";

import { useEffect, useRef, useState } from 'react';
import { useTranslation } from "react-i18next";
import { Loader2, Pencil, Plus } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { useProjects, type Project } from '@/hooks/useProjects';

export interface ProjectFormValues {
    name: string;
    root_path: string;
    description: string;
}

const FIELD_CLASS = "w-full bg-muted border-none rounded-xl p-3 focus:ring-2 ring-primary transition-all text-foreground";
const LABEL_CLASS = "text-xs font-bold uppercase tracking-wider text-muted-foreground";

/**
 * 新增或編輯專案的表單；`request.project` 有值就是編輯，先填好它的內容。`request` 換物件就把焦點移到名稱欄：
 * 表單在清單上方，從下面的卡片按編輯時要捲上來，不然看起來像沒反應。
 */
export function ProjectForm({ request, onSave, onCancel }: {
    request: { project?: Project };
    onSave: (values: ProjectFormValues) => Promise<void>;
    onCancel: () => void;
}) {
    const { t } = useTranslation();
    const { project } = request;
    const nameRef = useRef<HTMLInputElement>(null);
    const { fetchProjectSpace } = useProjects();
    const [space, setSpace] = useState<string | null>(null);
    // 專用空間登記前要清資料夾的工具暫存，最長 60 秒：存完之前不能再按一次
    const [isSaving, setIsSaving] = useState(false);
    const [form, setForm] = useState<ProjectFormValues>({
        name: project?.name ?? '',
        root_path: project?.root_path ?? '',
        description: project?.description ?? '',
    });

    useEffect(() => { nameRef.current?.focus(); }, [request]);

    useEffect(() => {
        let shown = true;
        fetchProjectSpace().then(found => { if (shown) setSpace(found); });
        return () => { shown = false; };
    }, [fetchProjectSpace]);

    const save = async () => {
        setIsSaving(true);
        try {
            await onSave(form);
        } finally {
            setIsSaving(false);
        }
    };

    const Icon = project ? Pencil : Plus;
    return (
        <div className="mb-8 p-6 bg-card rounded-2xl border border-primary/20 shadow-xl animate-in fade-in slide-in-from-top-4 duration-300">
            <h3 className="text-lg font-bold mb-4 flex items-center gap-2">
                <Icon className="text-primary" size={20} />{' '}
                {t(project ? 'projects.projects_view.edit_form_title' : 'projects.projects_view.create_form_title')}
            </h3>
            <div className="grid grid-cols-1 md:grid-cols-2 gap-4 mb-4">
                <div className="space-y-2">
                    <label htmlFor="project-name" className={LABEL_CLASS}>{t('projects.projects_view.field_name_label')}</label>
                    <input
                        id="project-name"
                        ref={nameRef}
                        className={`${FIELD_CLASS} scroll-mt-28`}
                        placeholder={t('projects.projects_view.field_name_placeholder')}
                        value={form.name}
                        onChange={e => setForm({...form, name: e.target.value})}
                    />
                </div>
                <div className="space-y-2 min-w-0">
                    <label htmlFor="project-root" className={LABEL_CLASS}>{t('projects.projects_view.field_root_path_label')}</label>
                    <input
                        id="project-root"
                        aria-describedby="project-root-help"
                        className={FIELD_CLASS}
                        placeholder={space
                            ? t('projects.projects_view.field_root_path_example', { path: `${space}/MyApp` })
                            : t('projects.projects_view.field_root_path_placeholder')}
                        value={form.root_path}
                        onChange={e => setForm({...form, root_path: e.target.value})}
                    />
                    <div id="project-root-help" className="space-y-2 text-xs leading-relaxed break-words">
                        {space && (
                            <p className="text-muted-foreground">
                                {t('projects.projects_view.project_space_hint', { space })}
                            </p>
                        )}
                        <div aria-live="polite">
                            {project && form.root_path !== project.root_path && (
                                <p className="text-foreground">{t('projects.projects_view.folder_change_notice')}</p>
                            )}
                        </div>
                    </div>
                </div>
            </div>
            <div className="space-y-2 mb-6">
                <label htmlFor="project-description" className={LABEL_CLASS}>{t('projects.projects_view.field_description_label')}</label>
                <textarea
                    id="project-description"
                    className={`${FIELD_CLASS} h-28`}
                    placeholder={t('projects.projects_view.field_description_placeholder')}
                    value={form.description}
                    onChange={e => setForm({...form, description: e.target.value})}
                />
            </div>
            <div className="flex justify-end gap-3">
                <Button variant="ghost" onClick={onCancel} disabled={isSaving} className="rounded-xl font-bold">{t('projects.projects_view.cancel_button')}</Button>
                <Button onClick={save} disabled={isSaving} className="rounded-xl px-8 font-bold">
                    {isSaving && <Loader2 className="w-4 h-4 animate-spin" aria-hidden="true" />}
                    {t('projects.projects_view.save_button')}
                </Button>
            </div>
        </div>
    );
}
