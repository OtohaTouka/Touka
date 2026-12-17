"use client";

import { useEffect, useState } from 'react';
import { useTranslation } from "react-i18next";
import { Loader2, Pencil, Plus } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { useProjects, type Project } from '@/hooks/useProjects';

export interface ProjectFormValues {
    name: string;
    root_path: string;
    description: string;
}

const LOCAL_EXAMPLE = 'D:/Projects/MyApp';
const FIELD_CLASS = "w-full bg-muted border-none rounded-xl p-3 focus:ring-2 ring-primary transition-all text-foreground";
const LABEL_CLASS = "text-xs font-bold uppercase tracking-wider text-muted-foreground";

/** 新增或編輯專案的表單；給 `project` 就是編輯，先填好它的內容。 */
export function ProjectForm({ project, onSave, onCancel }: {
    project?: Project;
    onSave: (values: ProjectFormValues) => Promise<void>;
    onCancel: () => void;
}) {
    const { t } = useTranslation();
    const { fetchProjectSpace } = useProjects();
    const [space, setSpace] = useState<string | null>(null);
    // 專用空間登記前要清資料夾的工具暫存，最長 60 秒：存完之前不能再按一次
    const [isSaving, setIsSaving] = useState(false);
    const [form, setForm] = useState<ProjectFormValues>({
        name: project?.name ?? '',
        root_path: project?.root_path ?? '',
        description: project?.description ?? '',
    });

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
                        className={FIELD_CLASS}
                        placeholder={t('projects.projects_view.field_name_placeholder')}
                        value={form.name}
                        onChange={e => setForm({...form, name: e.target.value})}
                    />
                </div>
                <div className="space-y-2 min-w-0">
                    <label htmlFor="project-root" className={LABEL_CLASS}>{t('projects.projects_view.field_root_path_label')}</label>
                    <input
                        id="project-root"
                        className={FIELD_CLASS}
                        placeholder={t('projects.projects_view.field_root_path_example', { path: space ? `${space}/MyApp` : LOCAL_EXAMPLE })}
                        value={form.root_path}
                        onChange={e => setForm({...form, root_path: e.target.value})}
                    />
                    {space && (
                        <p className="text-xs text-muted-foreground leading-relaxed break-words">
                            {t('projects.projects_view.project_space_hint', { space })}
                        </p>
                    )}
                    {project && form.root_path !== project.root_path && (
                        <p className="text-xs text-foreground leading-relaxed">
                            {t('projects.projects_view.folder_change_notice')}
                        </p>
                    )}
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
