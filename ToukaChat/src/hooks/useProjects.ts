"use client";
import { useCallback } from 'react';
import { getActiveProxyUrl, fetchTouka } from '@/lib/connections';
import { getSystemEpoch, getSystemNow } from '@/lib/time_utils';
import { getResponseDetailString, getResponseErrorCode, logSSOTError } from '@/lib/error_handler';
import type { ProjectSaveFailure } from '@/lib/project_save_wording';
import { projectDownloadFileName, type ProjectDownloadFailure } from '@/lib/project_download';
import type { PlaceRead } from '@/lib/project_place';
import type { NewFolderProject, NewFolderState, Project, ProjectPlaceWish, WorkspaceView } from '@/lib/types';

// O-fix: Project is the SSOT type in lib/types; re-exported here so existing
// `import { Project } from '@/hooks/useProjects'` consumers keep working without
// a second, drift-prone declaration.
export type { Project };

/** 存好之後，在電腦上跑的程式停了沒（ADR-0378）：還沒確認停下來的有幾個、是不是看不到。 */
export interface LeftRunning { still_stopping: number; unseen: boolean }

/** 存或刪專案的結果：成功，或被拒絕（帶伺服器給的錯誤碼與原因；斷線時兩個都沒有）。 */
export type ProjectSaveResult = { ok: true; left?: LeftRunning } | ({ ok: false } & ProjectSaveFailure);

export type ProjectToSave = Pick<Project, 'id' | 'name' | 'root_path' | 'description'> & { place?: ProjectPlaceWish };

/** 新增專案時要知道的；舊後端沒有的欄位是 null。 */
export interface ProjectSpace {
    /** 登記專用空間的專案時要寫的位置；這個部署沒有時是 null。 */
    space: string | null;
    /** 現在能不能在裡面建一個新的（ADR-0388）。 */
    newFolder: NewFolderState | null;
}

/** 下載的 zip 交給瀏覽器後，blob 網址留多久才放掉。 */
const DOWNLOAD_URL_LIFETIME_MS = 40_000;

/** 下載專案的結果：成功（已交給瀏覽器存檔），或被拒絕（帶錯誤碼與原因；斷線時兩個都沒有）。 */
export type ProjectDownloadResult = { ok: true } | ({ ok: false } & ProjectDownloadFailure);

/** 被拒絕的回應帶回錯誤碼與原因，畫面才說得出為什麼。 */
async function responseFailure(res: Response) {
    return {
        code: await getResponseErrorCode(res),
        reason: await getResponseDetailString(res, "reason"),
    };
}

export interface FileNode {
    name: string;
    type: 'file' | 'directory';
    path: string;
    size?: number;
    children?: FileNode[];
}

export interface ProjectOverview {
    project: {
        id: string;
        name: string;
        root_path: string;
        description: string;
    };
    recent_audits: Array<{
        action: string;
        summary: string;
        timestamp: number;
        agent_id: string;
    }>;
    sessions: Array<{
        id: string;
        title: string;
        updatedAt: number;
        agent_id: string;
    }>;
    agents: string[];
}

/** 專案的動作；清單在 `ProjectProvider`，存檔或刪除成功後由呼叫端重抓。 */
export function useProjects() {
    const saveProject = async (project: ProjectToSave): Promise<ProjectSaveResult> => {
        try {
            const proxyUrl = getActiveProxyUrl();
            const payload = {
                ...project,
                updatedAt: getSystemEpoch()
            };

            const res = await fetchTouka(proxyUrl, "/v1/ui/projects/save", {
                method: 'POST',
                body: JSON.stringify(payload)
            });
            // fetchTouka 不對非 2xx 丟例外；須顯式檢查 res.ok，否則被後端拒絕（如越界
            // root_path 422、權限 403）仍回成功，使 UI 佯裝儲存成功（誤導使用者）。
            // 被拒絕時帶回錯誤碼與原因（專用空間的登記規則，ADR-0332），畫面才說得出為什麼。
            if (!res.ok) {
                const failure = await responseFailure(res);
                logSSOTError(new Error(`projects/save failed: HTTP ${res.status}`), "useProjects:saveProject");
                return { ok: false, ...failure };
            }
            return { ok: true, left: await res.json() };
        } catch (error) {
            logSSOTError(error, "useProjects:saveProject");
            return { ok: false };
        }
    };

    /** 建一個新資料夾並登記成專案（ADR-0388）；編號由伺服器給。 */
    const createProjectInNewFolder = async (wanted: NewFolderProject): Promise<ProjectSaveResult> => {
        try {
            const res = await fetchTouka(getActiveProxyUrl(), "/v1/ui/projects/new-folder", {
                method: 'POST',
                body: JSON.stringify(wanted)
            });
            if (res.ok) return { ok: true };
            const failure = await responseFailure(res);
            logSSOTError(new Error(`projects/new-folder failed: HTTP ${res.status}`), "useProjects:createProjectInNewFolder");
            return { ok: false, ...failure };
        } catch (error) {
            logSSOTError(error, "useProjects:createProjectInNewFolder");
            return { ok: false };
        }
    };

    const deleteProject = async (id: string): Promise<ProjectSaveResult> => {
        try {
            const proxyUrl = getActiveProxyUrl();
            const res = await fetchTouka(proxyUrl, `/v1/ui/projects/${id}`, { method: 'DELETE' });
            if (!res.ok) {
                const failure = await responseFailure(res);
                logSSOTError(new Error(`projects/delete failed: HTTP ${res.status}`), "useProjects:deleteProject");
                return { ok: false, ...failure };
            }
            return { ok: true, left: await res.json() };
        } catch (error) {
            logSSOTError(error, "useProjects:deleteProject");
            return { ok: false };
        }
    };

    /** 專案的資料夾在哪裡，和改它時要送回去的比對碼；只有主人讀得到，不是主人的說出是哪一種（ADR-0378）。 */
    const fetchProjectPlace = useCallback(async (id: string): Promise<PlaceRead> => {
        try {
            const res = await fetchTouka(getActiveProxyUrl(), `/v1/ui/projects/${encodeURIComponent(id)}/place`);
            if (res.ok) return { kind: 'mine', place: await res.json() };
            const { reason } = await responseFailure(res);
            if (reason === 'not_your_project') return { kind: 'theirs' };
            if (reason === 'project_has_no_owner') return { kind: 'nobodys' };
            return { kind: res.status === 403 ? 'gone' : 'failed' };
        } catch (error) {
            logSSOTError(error, "useProjects:fetchProjectPlace");
            return { kind: 'failed' };
        }
    }, []);

    // 下載專用空間的專案（ADR-0332 PR B）：經 fetchTouka 帶登入拿 zip，交給瀏覽器存檔；
    // 不做帶 token 的下載連結。
    const downloadProject = async (project: Project): Promise<ProjectDownloadResult> => {
        try {
            const proxyUrl = getActiveProxyUrl();
            const path = `/v1/ui/projects/${encodeURIComponent(project.id)}/download`;
            const res = await fetchTouka(proxyUrl, path);
            if (!res.ok) {
                const failure = await responseFailure(res);
                logSSOTError(new Error(`projects/download failed: HTTP ${res.status}`), "useProjects:downloadProject");
                return { ok: false, ...failure };
            }
            const url = URL.createObjectURL(await res.blob());
            const link = document.createElement("a");
            link.href = url;
            link.download = projectDownloadFileName(project.name, getSystemNow());
            document.body.appendChild(link);
            link.click();
            document.body.removeChild(link);
            // 有些瀏覽器在點下去之後才開始讀 blob：等一下再放掉（和 FileSaver.js 相同的 40 秒）
            setTimeout(() => URL.revokeObjectURL(url), DOWNLOAD_URL_LIFETIME_MS);
            return { ok: true };
        } catch (error) {
            logSSOTError(error, "useProjects:downloadProject");
            return { ok: false };
        }
    };

    const fetchProjectOverview = useCallback(async (projectId: string) => {
        try {
            const proxyUrl = getActiveProxyUrl();
            const res = await fetchTouka(proxyUrl, `/v1/ui/projects/${projectId}/overview`);
            if (!res.ok) throw new Error(`projects/overview failed: HTTP ${res.status}`);
            return await res.json();
        } catch (error) {
            logSSOTError(error, "useProjects:fetchProjectOverview");
            return null;
        }
    }, []);

    const fetchProjectFiles = useCallback(async (projectId: string) => {
        try {
            const proxyUrl = getActiveProxyUrl();
            const res = await fetchTouka(proxyUrl, `/v1/ui/projects/${projectId}/files`);
            if (!res.ok) throw new Error(`projects/files failed: HTTP ${res.status}`);
            const data = await res.json();
            return data.tree || [];
        } catch (error) {
            logSSOTError(error, "useProjects:fetchProjectFiles");
            return [];
        }
    }, []);

    const fetchWorkspaceRoot = useCallback(async () => {
        try {
            const proxyUrl = getActiveProxyUrl();
            const res = await fetchTouka(proxyUrl, "/v1/ui/settings/workspace");
            if (res.ok) {
                const data = await res.json();
                return data.workspace_root;
            }
            return "";
        } catch (error) {
            logSSOTError(error, "useProjects:fetchWorkspaceRoot");
            return "";
        }
    }, []);

    /** 專用空間在哪裡、能不能建新資料夾；讀不到時是 null。 */
    const fetchProjectSpace = useCallback(async (): Promise<ProjectSpace | null> => {
        try {
            const res = await fetchTouka(getActiveProxyUrl(), "/v1/ui/settings/workspace");
            if (!res.ok) return null;
            const view: Partial<WorkspaceView> = await res.json();
            return { space: view.project_space ?? null, newFolder: view.new_folder ?? null };
        } catch (error) {
            logSSOTError(error, "useProjects:fetchProjectSpace");
            return null;
        }
    }, []);

    const saveWorkspaceRoot = async (path: string) => {
        try {
            const proxyUrl = getActiveProxyUrl();
            const res = await fetchTouka(proxyUrl, "/v1/ui/settings/workspace", {
                method: 'POST',
                body: JSON.stringify({ workspace_root: path })
            });
            return res.ok;
        } catch (error) {
            logSSOTError(error, "useProjects:saveWorkspaceRoot");
            return false;
        }
    };

    return {
        saveProject,
        createProjectInNewFolder,
        deleteProject,
        fetchProjectPlace,
        downloadProject,
        fetchProjectOverview,
        fetchProjectFiles,
        fetchWorkspaceRoot,
        fetchProjectSpace,
        saveWorkspaceRoot
    };
}
