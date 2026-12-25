"use client";

import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { toast } from 'sonner';
import { FileDown, Loader2, Save, ShieldCheck } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Textarea } from '@/components/ui/textarea';
import { errorMsg } from '@/lib/error_handler';
import { cn } from '@/lib/utils';
import { useProjectReviewerRules, type ReviewerRulesFailure } from '@/hooks/useProjectReviewerRules';

/**
 * 專案的「給審查員的規則」（ADR-0340 E3）：Auto 審查員判放行時，另外對照這些規則檢查一次。
 * 只有人類的專案主人或管理員能改；匯入只把 AGENTS.md 的內容放進欄位，按儲存才寫入。
 */
export default function ProjectReviewerRules({ projectId, canImport = true }: {
    projectId: string;
    /** 檔案在電腦上的專案讀不到 AGENTS.md（ADR-0378）。 */
    canImport?: boolean;
}) {
    const { t } = useTranslation();
    const { view, isLoading, save, importFromAgentsFile } = useProjectReviewerRules(projectId);
    // 還沒改過時是 null（顯示存著的規則）；改了或匯入之後才有自己的內容
    const [draft, setDraft] = useState<string | null>(null);
    const [busy, setBusy] = useState<'save' | 'import' | null>(null);

    if (isLoading && !view) {
        return <Loader2 className="w-4 h-4 animate-spin text-muted-foreground" aria-label={t('projects.reviewer_rules.loading')} />;
    }
    if (!view) return null;

    const text = draft ?? view.rules;
    const tooLong = text.length > view.max_chars;
    const changed = text !== view.rules;
    const failed = (result: ReviewerRulesFailure, fallback: string) => {
        toast.error(result.code ? errorMsg(result.code) : fallback);
    };

    const handleImport = async () => {
        setBusy('import');
        try {
            const result = await importFromAgentsFile();
            if (!result.ok) {
                failed(result, t('projects.reviewer_rules.import_failed'));
                return;
            }
            setDraft(result.text);
            toast.message(
                result.too_long
                    ? t('projects.reviewer_rules.imported_too_long', { max: view.max_chars })
                    : t('projects.reviewer_rules.imported'),
            );
            // 看不見的字元由伺服器拿掉（存的時候也會拒收）：告訴人拿掉了幾個
            if (result.hidden_removed > 0) {
                toast.warning(t('projects.reviewer_rules.hidden_removed', { n: result.hidden_removed }));
            }
        } finally {
            setBusy(null);
        }
    };

    const handleSave = async () => {
        setBusy('save');
        try {
            const result = await save(text);
            if (result.ok) {
                setDraft(null);
                toast.success(t('projects.reviewer_rules.saved'));
            } else {
                failed(result, t('projects.reviewer_rules.save_failed'));
            }
        } finally {
            setBusy(null);
        }
    };

    return (
        <section className="flex flex-col gap-2" aria-labelledby="project-reviewer-rules-title">
            <div className="flex items-center gap-2 mb-1">
                <ShieldCheck className="w-4 h-4 text-primary" />
                <h3 id="project-reviewer-rules-title" className="text-xs font-black uppercase tracking-widest text-muted-foreground">
                    {t('projects.reviewer_rules.title')}
                </h3>
            </div>
            <p className="text-xs text-muted-foreground leading-relaxed">{t('projects.reviewer_rules.explain')}</p>
            <Textarea
                value={text}
                onChange={(e) => setDraft(e.target.value)}
                readOnly={!view.can_edit}
                aria-label={t('projects.reviewer_rules.field_label')}
                placeholder={t('projects.reviewer_rules.placeholder')}
                className="h-40 text-xs font-mono"
            />
            <div className="flex items-center justify-between gap-2">
                <span className={cn('text-xs tabular-nums', tooLong ? 'text-destructive font-bold' : 'text-muted-foreground')}>
                    {t('projects.reviewer_rules.char_count', { n: text.length, max: view.max_chars })}
                </span>
                {view.can_edit && (
                    <div className="flex gap-2">
                        {canImport && <Button size="sm" variant="outline" onClick={handleImport} disabled={busy !== null}>
                            {busy === 'import' ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <FileDown className="w-3.5 h-3.5" />}
                            {t('projects.reviewer_rules.import')}
                        </Button>}
                        <Button size="sm" onClick={handleSave} disabled={busy !== null || tooLong || !changed}>
                            {busy === 'save' ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Save className="w-3.5 h-3.5" />}
                            {t('projects.reviewer_rules.save')}
                        </Button>
                    </div>
                )}
            </div>
            {tooLong && <p className="text-xs text-destructive">{t('projects.reviewer_rules.too_long', { max: view.max_chars })}</p>}
            {!view.can_edit && <p className="text-xs text-muted-foreground italic">{t('projects.reviewer_rules.read_only')}</p>}
            <p className="text-xs text-muted-foreground italic border-t border-border/50 pt-2">{t('projects.reviewer_rules.provider_note')}</p>
        </section>
    );
}
