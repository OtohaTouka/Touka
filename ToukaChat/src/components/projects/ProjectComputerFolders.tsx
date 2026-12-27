"use client";

import { Monitor } from 'lucide-react';
import { useTranslation } from "react-i18next";
import type { LocalHelperFolders } from '@/hooks/settings/useLocalHelperFolders';
import type { Project } from '@/lib/types';
import { shownFolders } from './computer_folders';

/** 放在電腦上的專案用哪些資料夾、現在能做什麼（ADR-0378）；小幫手整塊的狀態由外面說一次。 */
export function ProjectComputerFolders({ project, read }: { project: Project; read: LocalHelperFolders | null }) {
    const { t } = useTranslation();
    const { owned_by, computer_folders: chosen } = project;
    const problem = owned_by === 'someone_else' ? 'theirs' : owned_by === 'nobody' ? 'nobodys'
        : !chosen ? 'unread' : chosen.length ? null : 'none';
    return (
        <div className="flex items-start gap-2 text-sm text-muted-foreground font-medium bg-muted/50 p-2 rounded-lg">
            <Monitor size={14} className="shrink-0 mt-1" aria-hidden="true" />
            {problem ? <p>{t(`projects.place.card.${problem}`)}</p> : (
                <ul className="min-w-0 space-y-1" aria-label={t('projects.place.computer')}>
                    {shownFolders(chosen ?? [], read).map((folder) => (
                        <li key={folder.key} className="break-words">
                            <span className="text-foreground">{folder.name}</span>
                            {folder.way && <span className="block text-xs">{t(`projects.place.way.${folder.way}`)}</span>}
                        </li>
                    ))}
                </ul>
            )}
        </div>
    );
}
