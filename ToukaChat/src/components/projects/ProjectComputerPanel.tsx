"use client";

import { useTranslation } from "react-i18next";
import { useAuth } from '@/contexts/AuthContext';
import { useLocalHelperFolders } from '@/hooks/settings/useLocalHelperFolders';
import { useLocalLease } from '@/hooks/settings/useLocalLease';
import { cannotUseComputer } from '@/lib/chat/messageNavigation';
import type { Project, Session } from '@/lib/types';
import { helperNotice, shownFolders } from './computer_folders';
import { ProjectComputerFolders } from './ProjectComputerFolders';

/**
 * 右側欄：放在電腦上的專案用哪些資料夾，和這段對話的靈魂還缺什麼才用得到（ADR-0378）。
 * 右側欄收起來就不問小幫手。
 */
export function ProjectComputerPanel({ project, session, isOpen }: { project: Project; session?: Session; isOpen: boolean }) {
    const { t } = useTranslation();
    const { user } = useAuth();
    const asks = user?.role === 'admin' && project.owned_by === 'you';
    const helper = useLocalHelperFolders(asks && isOpen);
    const read = asks ? helper : null;
    const ways = new Set(shownFolders(project.computer_folders ?? [], read).map((one) => one.way));
    const runs = ways.has('executable');
    const { lease } = useLocalLease(asks && isOpen && runs);
    const notice = project.owned_by === 'you' ? helperNotice(read) : null;

    const choice = helper.kind === 'loaded' ? helper.data.choices?.find((one) => one.id === session?.agent_id) : undefined;
    const missing = choice?.missing_tools ?? [];
    // 0.19.0 起，可以跑程式的資料夾也用檔案工具看（ADR-0353）
    const looks = helper.kind === 'loaded' && helper.data.sets_workspaces === true;
    const state = lease.kind === 'loaded' ? lease.data.state : 'active';
    const lacks = cannotUseComputer(session) ? ['apart'] : choice?.shared ? ['shared'] : [
        (ways.has('read_only') || ways.has('writable') || (runs && looks)) && missing.includes('local_files') && 'files_tool',
        runs && missing.includes('local_terminal') && 'program_tool',
        runs && (!session?.agent_id || !!choice) && state !== 'active' && (state === 'none' || state === 'ended' ? 'lease' : 'lease_stuck'),
    ].filter((one) => one !== false);

    return (
        <div className="flex flex-col gap-2">
            <ProjectComputerFolders project={project} read={read} />
            {notice && <p className="text-xs text-foreground">{t(notice)}</p>}
            {lacks.map((lack) => (
                <p key={lack} className="text-xs text-foreground">{t(`projects.place.lacks.${lack}`, { soul: session?.agent_id })}</p>
            ))}
        </div>
    );
}
