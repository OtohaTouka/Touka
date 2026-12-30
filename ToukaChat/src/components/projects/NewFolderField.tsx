"use client";

import type { RefObject } from 'react';
import { useTranslation } from "react-i18next";

const WAYS = ['make', 'existing'] as const;
export type FolderWay = (typeof WAYS)[number];

/** 新增專案時資料夾從哪來（ADR-0397）；只有現在能建新的才出現。 */
export function FolderWayChoice({ way, onChange, legendClass }: {
    way: FolderWay;
    onChange: (way: FolderWay) => void;
    legendClass: string;
}) {
    const { t } = useTranslation();
    return (
        <fieldset className="mb-4 space-y-2">
            <legend className={legendClass}>{t('projects.new_folder.way_label')}</legend>
            {WAYS.map((one) => (
                <label key={one} className="flex items-start gap-2 text-sm text-foreground">
                    <input type="radio" name="project-folder-way" className="mt-1" checked={way === one} onChange={() => onChange(one)} />
                    {t(`projects.new_folder.${one}`)}
                </label>
            ))}
        </fieldset>
    );
}

/** 新資料夾的名稱；能不能用由伺服器判斷。 */
export function NewFolderName({ value, onChange, space, missing, focusRef, labelClass, fieldClass }: {
    value: string;
    onChange: (folder: string) => void;
    space: string | null;
    missing: string | null;
    focusRef: RefObject<HTMLInputElement | null>;
    labelClass: string;
    fieldClass: string;
}) {
    const { t } = useTranslation();
    return (
        <div className="space-y-2 min-w-0">
            <label htmlFor="project-new-folder" className={labelClass}>{t('projects.new_folder.name_label')}</label>
            <input
                id="project-new-folder"
                ref={focusRef}
                aria-describedby="project-new-folder-help"
                className={fieldClass}
                placeholder={t('projects.new_folder.name_placeholder')}
                value={value}
                onChange={e => onChange(e.target.value)}
            />
            {missing && <p role="alert" className="text-sm text-destructive">{missing}</p>}
            <p id="project-new-folder-help" className="text-xs leading-relaxed break-words text-muted-foreground">
                {t('projects.new_folder.help', { space })}
            </p>
        </div>
    );
}
