"use client";

import { useTranslation } from "react-i18next";
import { Button } from '@/components/ui/button';
import { useAuth } from '@/contexts/AuthContext';

/** 到設定的「本機小幫手」（只有管理員有那一頁）。開新分頁：表單填到一半的還在。 */
export function HelperSettingsLink() {
    const { t } = useTranslation();
    const { user } = useAuth();
    if (user?.role !== 'admin') return null;
    return (
        <Button asChild variant="outline" size="sm">
            <a href="?view=settings&tab=local_helper" target="_blank" rel="noopener noreferrer">{t('projects.place.open_settings')}</a>
        </Button>
    );
}
