"use client";

import { useTranslation } from "react-i18next";
import { useAuth } from '@/contexts/AuthContext';
import { useLocalHelperFolders } from '@/hooks/settings/useLocalHelperFolders';
import { useLocalLease } from '@/hooks/settings/useLocalLease';
import type { Project } from '@/lib/types';
import { helperNotice, shownFolders } from './computer_folders';
import { ProjectComputerFolders } from './ProjectComputerFolders';

/**
 * 右側欄：放在電腦上的專案用哪些資料夾，和這段對話的靈魂還缺什麼才用得到（ADR-0378）。
 * 右側欄收起來就不問小幫手。
 */
export function ProjectComputerPanel({ project, soul, isOpen }: { project: Project; soul?: string; isOpen: boolean }) {
    const { t } = useTranslation();
    const { user } = useAuth();
    const asks = user?.role === 'admin' && project.owned_by === 'you';
    const helper = useLocalHelperFolders(asks && isOpen);
    const read = asks ? helper : null;
    const ways = new Set(shownFolders(project.computer_folders ?? [], read).map((one) => one.way));
    const runs = ways.has('executable');
    const { lease } = useLocalLease(asks && isOpen && runs);
    const notice = project.owned_by === 'you' ? helperNotice(read) : null;

    const choices = helper.kind === 'loaded' ? helper.data.choices ?? [] : [];
    const missing = choices.find((one) => one.id === soul)?.missing_tools ?? [];
    const lacks = [
        (ways.has('read_only') || ways.has('writable')) && missing.includes('local_files') && 'files_tool',
        runs && missing.includes('local_terminal') && 'program_tool',
        runs && lease.kind === 'loaded' && lease.data.state !== 'active' && 'lease',
    ].filter((one) => one !== false);

    return (
        <div className="flex flex-col gap-2">
            <ProjectComputerFolders project={project} read={read} />
            {notice && <p className="text-xs text-foreground">{t(notice)}</p>}
            {lacks.map((lack) => (
                <p key={lack} className="text-xs text-foreground">{t(`projects.place.lacks.${lack}`, { soul })}</p>
            ))}
        </div>
    );
}
