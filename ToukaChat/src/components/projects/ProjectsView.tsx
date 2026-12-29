"use client";

import { useState, useEffect, useRef, useCallback } from 'react';
import { useTranslation } from "react-i18next";
import { Folder, Plus, Calendar, HardDrive, Pencil, Trash2, AlertCircle, Download } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { useAuth } from '@/contexts/AuthContext';
import { useLocalHelperFolders } from '@/hooks/settings/useLocalHelperFolders';
import { useChat } from '@/lib/providers/ChatProvider';
import { useModels } from '@/lib/providers/ModelProvider';
import { useProjects as useProjectList } from '@/lib/providers/ProjectProvider';
import { useSessionList } from '@/lib/providers/SessionListProvider';
import { getSystemEpoch, formatToTaipeiDate } from '@/lib/time_utils';

import { toast } from 'sonner';
import { useProjects, Project, type LeftRunning, type ProjectSaveResult } from '@/hooks/useProjects';
import { NEW_FOLDER_FAILED, projectSaveFailureText } from '@/lib/project_save_wording';
import { projectDownloadFailureText } from '@/lib/project_download';
import { useConfirmToast } from '@/hooks/useConfirmToast';
import { helperNotice } from './computer_folders';
import { HelperSettingsLink } from './HelperSettingsLink';
import { ProjectComputerFolders } from './ProjectComputerFolders';
import { ProjectForm, type ProjectFormValues } from './ProjectForm';

/** 開著的表單：沒有 `project` 就是新增。`serial` 每開一張新的就換；再按同一個只換物件，表單回到畫面上。 */
interface OpenForm { serial: number; project?: Project }

/** 改好了，在電腦上跑的程式還沒確認停下來（ADR-0378）；`theirs`：刪的是別人的，要在他的電腦上看。 */
interface Unsettled extends LeftRunning { name: string; theirs?: boolean }

export function ProjectsView() {
    const { t } = useTranslation();
    const { handleNewSession } = useChat();
    const { availableModels } = useModels();
    const { projects, isLoading, refreshProjects } = useProjectList();
    const { refreshSessions } = useSessionList();
    const { saveProject, createProjectInNewFolder, deleteProject, downloadProject } = useProjects();
    const { confirmToast } = useConfirmToast();
    const { user } = useAuth();
    const isAdmin = user?.role === 'admin';
    const [openForm, setOpenForm] = useState<OpenForm | null>(null);
    const [picking, setPicking] = useState(false); // 表單選了「我的電腦上」
    const [unsettled, setUnsettled] = useState<Unsettled | null>(null);
    const mineOnComputer = projects.some(one => one.owned_by === 'you');
    // 用得到才問小幫手：能配對的只有管理員
    const [again, setAgain] = useState(0);
    const reread = useCallback(() => setAgain((value) => value + 1), []);
    const helper = useLocalHelperFolders(isAdmin && (mineOnComputer || picking), again);
    const folders = isAdmin ? helper : null;
    const helperSays = mineOnComputer ? helperNotice(folders) : null;
    const opened = useRef(0);
    const openedFrom = useRef<Element | null>(null);
    // 正在打包下載的專案（伺服器同時只做一個，打包時按鈕停用）
    const [downloadingId, setDownloadingId] = useState<string | null>(null);

    useEffect(() => {
        refreshProjects();
    }, [refreshProjects]);

    // 零個只是這一次沒有要停的，不代表之前的停好了：不收掉
    const settle = (left: LeftRunning | undefined, whose: Pick<Unsettled, 'name' | 'theirs'>) => {
        if (left && (left.still_stopping > 0 || left.unseen)) setUnsettled({ ...left, ...whose });
    };

    const showForm = (project?: Project) => {
        openedFrom.current = document.activeElement;
        opened.current += 1;
        const serial = opened.current;
        setOpenForm(current => (current && current.project?.id === project?.id ? { ...current } : { serial, project }));
    };

    // 取消：焦點還給剛才按的那個按鈕（按編輯時移到上方的表單了）
    const closeForm = () => {
        setOpenForm(null);
        if (openedFrom.current instanceof HTMLElement) openedFrom.current.focus();
    };

    const handleSave = async (values: ProjectFormValues, folder?: string): Promise<ProjectSaveResult> => {
        if (!openForm) return { ok: false };

        // 編輯帶原本的編號：後端同一個端點就是更新
        const id = openForm.project?.id ?? `proj-${getSystemEpoch()}`;
        const result = folder === undefined
            ? await saveProject({ id, ...values })
            : await createProjectInNewFolder({ name: values.name, description: values.description, folder });

        if (result.ok) {
            // 存的時候改開了別的表單（清工具暫存最長 60 秒）：那一個不關；重開的是同一個專案就一起關，
            // 它填的是存之前的舊內容
            setOpenForm(current => (current?.serial === openForm.serial || current?.project?.id === id ? null : current));
            settle(result.left, { name: values.name });
            await refreshProjects();
        } else {
            // D-fix: 後端拒絕（403 權限 / 422 越界 root_path / 5xx）時表單保持開啟並提示，
            // 不再靜默假成功；專用空間的登記規則（ADR-0332）說出被拒絕的原因。
            toast.error(projectSaveFailureText(t, result, folder === undefined ? undefined : NEW_FOLDER_FAILED));
            // 建資料夾沒成功都重抓：斷線、逾時的那一次其實建好了，清單才看得到，不會換個名稱又建一個
            if (folder !== undefined) await refreshProjects();
        }
        return result;
    };

    const handleDelete = ({ id, name, on_computer, owned_by }: Project) => {
        confirmToast(
            t(on_computer ? 'projects.place.delete_confirm' : 'projects.projects_view.delete_confirm_message'),
            async () => {
                // D-fix: 顯式檢查刪除結果，失敗時提示（deleteProject 現依 res.ok 誠實回傳）。
                const result = await deleteProject(id);
                if (!result.ok) {
                    toast.error(projectSaveFailureText(t, result, 'delete_failed'));
                    return;
                }
                settle(result.left, { name, theirs: owned_by === 'someone_else' });
                // 正在編輯的就是它：收起表單，不然再按儲存會用同一個編號把它建回來
                setOpenForm(current => (current?.project?.id === id ? null : current));
                // 刪專案會清掉它底下對話的專案欄，對話版本跟著變：不重抓對話，下一則會存不進去
                await Promise.all([refreshProjects(), refreshSessions()]);
            },
            // P-fix: confirmToast 的第 3 參數是「確認按鈕標籤」而非標題；改用語意正確的鍵。
            t('projects.projects_view.delete_confirm_button'),
        );
    };


    // 下載專用空間的專案（ADR-0332 PR B）：zip 裡是代理人寫的程式，先提醒用 VS Code 時選不信任。
    const handleDownload = (project: Project) => {
        confirmToast(
            t('projects.projects_view.download_confirm_message'),
            async () => {
                setDownloadingId(project.id);
                try {
                    const result = await downloadProject(project);
                    if (!result.ok) toast.error(projectDownloadFailureText(t, result));
                } finally {
                    setDownloadingId(null);
                }
            },
            t('projects.projects_view.download_confirm_button'),
        );
    };

    const startProjectSession = (project: Project) => {
        if (availableModels.length > 0) {
            handleNewSession(project.id);
            // 觸發視圖切換事件
            window.dispatchEvent(new CustomEvent("touka_switch_view", { detail: "chat" }));
        } else {
            toast.error(t('projects.projects_view.no_model_alert'));
        }
    };

  return (
        <div className="flex-1 overflow-y-auto p-8 bg-background/50">
            <div className="max-w-6xl mx-auto">
                <div className="flex items-center justify-between mb-8">
                    <div>
                        <h1 className="text-3xl font-black tracking-tight text-foreground flex items-center gap-3">
                            <Folder className="text-primary" size={32} />
                            {t('projects.projects_view.page_title')}
                        </h1>
                        <p className="text-muted-foreground mt-2 font-medium">{t('projects.projects_view.page_subtitle')}</p>
                    </div>
                    <Button 
                        onClick={() => showForm()}
                        className="rounded-xl px-6 py-6 h-auto font-bold text-base shadow-lg shadow-primary/20 hover:scale-105 transition-transform gap-2"
                    >
                        <Plus size={20} /> {t('projects.projects_view.add_project_button')}
                    </Button>
                </div>

                <div role="status">
                    {unsettled && (
                        <div className="mb-8 p-4 space-y-3 rounded-2xl border border-border bg-card text-sm text-foreground">
                            <p>
                                {t(`projects.place.left.${unsettled.still_stopping > 0 ? 'still' : 'unseen'}`, { n: unsettled.still_stopping, name: unsettled.name })}
                                {t(`projects.place.left.${unsettled.theirs ? 'owner' : isAdmin ? 'admin' : 'other'}`)}
                            </p>
                            {!unsettled.theirs && <HelperSettingsLink />}
                        </div>
                    )}
                </div>

                {openForm && (
                    <ProjectForm
                        key={openForm.serial}
                        request={openForm}
                        project={openForm.project && (projects.find(one => one.id === openForm.project?.id) ?? openForm.project)}
                        isAdmin={isAdmin}
                        read={folders}
                        onReread={reread}
                        downloading={downloadingId}
                        onDownload={handleDownload}
                        onComputer={setPicking}
                        onSave={handleSave}
                        onStale={refreshProjects}
                        onCancel={closeForm}
                    />
                )}

                {helperSays && <div className="mb-6 flex flex-wrap items-center gap-3 text-sm text-foreground"><p>{t(helperSays)}</p><HelperSettingsLink /></div>}

                {isLoading ? (
                    <div className="flex flex-col items-center justify-center py-20 opacity-50">
                        <div className="animate-spin rounded-full h-12 w-12 border-4 border-primary border-t-transparent mb-4"></div>
                        <p className="font-bold">{t('projects.projects_view.loading')}</p>
                    </div>
                ) : projects.length === 0 && !openForm ? (
                    <div className="text-center py-20 bg-card/50 rounded-3xl border-2 border-dashed border-border">
                        <div className="bg-muted w-20 h-20 rounded-full flex items-center justify-center mx-auto mb-6 text-muted-foreground">
                            <HardDrive size={40} />
                        </div>
                        <h3 className="text-xl font-bold mb-2 text-foreground">{t('projects.projects_view.empty_title')}</h3>
                        <p className="text-muted-foreground mb-8 max-w-md mx-auto">{t('projects.projects_view.empty_description')}</p>
                        <Button onClick={() => showForm()} variant="outline" className="rounded-xl font-bold gap-2">
                            <Plus size={18} /> {t('projects.projects_view.empty_start_button')}
                        </Button>
                    </div>
                ) : (
                    <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-6">
                        {projects.map(project => (
                            <div key={project.id} className="group relative bg-card rounded-3xl border border-border p-6 shadow-sm hover:shadow-xl hover:border-primary/30 transition-all duration-300">
                                <div className="flex items-start justify-between mb-4">
                                    <div className="bg-primary/10 p-3 rounded-2xl text-primary group-hover:scale-110 transition-transform duration-300">
                                        <Folder size={24} />
                                    </div>
                                    <div className="flex gap-1 opacity-100 md:opacity-0 md:group-hover:opacity-100 md:group-focus-within:opacity-100 transition-opacity">
                                        <Button
                                            variant="ghost"
                                            size="icon"
                                            aria-label={t('projects.projects_view.edit_project_aria', { name: project.name })}
                                            onClick={() => showForm(project)}
                                            className="h-9 w-9 text-muted-foreground hover:text-foreground rounded-lg"
                                        >
                                            <Pencil size={18} />
                                        </Button>
                                        <Button
                                            variant="ghost"
                                            size="icon"
                                            aria-label={t('projects.projects_view.delete_project_aria', { name: project.name })}
                                            onClick={() => handleDelete(project)}
                                            className="h-9 w-9 text-muted-foreground hover:text-destructive hover:bg-destructive/10 rounded-lg"
                                        >
                                            <Trash2 size={18} />
                                        </Button>
                                    </div>
                                </div>
                                <h3 className="text-xl font-bold mb-2 group-hover:text-primary transition-colors text-foreground">{project.name}</h3>
                                <div className="space-y-3 mb-6">
                                    {project.on_computer ? <ProjectComputerFolders project={project} read={folders} /> : (
                                    <div className="flex items-center gap-2 text-sm text-muted-foreground font-medium bg-muted/50 p-2 rounded-lg truncate">
                                        <HardDrive size={14} className="shrink-0" />
                                        <span className="truncate">{project.root_path}</span>
                                    </div>
                                    )}
                                    {project.description && (
                                        <p className="text-sm text-muted-foreground line-clamp-2 h-10 leading-relaxed">
                                            {project.description}
                                        </p>
                                    )}
                                    <div className="flex items-center gap-2 text-xs font-bold uppercase tracking-widest text-muted-foreground">
                                        <Calendar size={12} />
                                        {t('projects.projects_view.updated_at', { date: formatToTaipeiDate(project.updatedAt) })}
                                    </div>
                                </div>
                                {project.on_computer && project.owned_by !== 'you' && (
                                    <p className="mb-2 text-xs text-muted-foreground">
                                        {t(`projects.place.no_chat.${project.owned_by === 'nobody' ? 'nobodys' : 'theirs'}`)}
                                    </p>
                                )}
                                <div className="flex gap-2 pt-2 border-t border-border/50 mt-auto">
                                    <Button 
                                        className="flex-1 rounded-xl font-bold text-xs gap-2 py-5"
                                        disabled={project.on_computer && project.owned_by !== 'you'}
                                        onClick={() => startProjectSession(project)}
                                    >
                                        <Plus size={14} /> {t('projects.projects_view.open_session_button')}
                                    </Button>
                                    {!project.on_computer && <Button
                                        variant="outline"
                                        aria-label={t('projects.projects_view.download_aria', { name: project.name })}
                                        className="rounded-xl font-bold text-xs gap-2 py-5"
                                        disabled={downloadingId !== null}
                                        onClick={() => handleDownload(project)}
                                    >
                                        <Download size={14} />{' '}
                                        {downloadingId === project.id
                                            ? t('projects.projects_view.download_in_progress')
                                            : t('projects.projects_view.download_button')}
                                    </Button>}
                                </div>
                            </div>
                        ))}
                    </div>
                )}

                <div className="mt-12 p-6 rounded-3xl bg-accent/10 border border-primary/20 flex items-start gap-4">
                    <div className="p-3 bg-primary/10 rounded-2xl text-primary shrink-0">
                        <AlertCircle size={24} />
                    </div>
                    <div>
                        <h4 className="font-bold text-foreground mb-1">{t('projects.projects_view.about_title')}</h4>
                        <p className="text-sm text-muted-foreground leading-relaxed whitespace-pre-line">
                            {t('projects.projects_view.about_description')}
                        </p>
                    </div>
                </div>
            </div>
        </div>
    );
}
