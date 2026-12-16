"use client";

import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { toast } from 'sonner';
import { ExternalLink, KeyRound, Trash2 } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Dialog, DialogContent, DialogDescription, DialogTitle } from '@/components/ui/dialog';
import { errorMsg } from '@/lib/error_handler';
import { useChat } from '@/lib/providers/ChatProvider';
import { useSessionList } from '@/lib/providers/SessionListProvider';
import { formatToTaipeiDate } from '@/lib/time_utils';
import type { ReviewGrantView } from '@/lib/types';
import { ANNOUNCEMENT_KEEP, showHidden } from '@/lib/visible_text';
import { useProjectReviewGrants } from '@/hooks/useProjectReviewGrants';

const EMOJI_STYLE = '\ufe0f'; // 表情符號後面的樣式字元，標出來只會干擾
const shown = (text: string) => showHidden(text, ANNOUNCEMENT_KEEP + EMOJI_STYLE);

/**
 * 專案的授權清單（ADR-0357）：審查員從專案主人說過的話記下「以後不用問」的事。
 * 人在這裡看每一筆的完整原話，也可以刪；新增只有審查員能做。沒有任何一筆就不佔位置。
 */
export default function ProjectReviewGrants({ projectId, refresh }: { projectId: string; refresh: number }) {
    const { t } = useTranslation();
    const { grants, failed, remove } = useProjectReviewGrants(projectId, refresh);
    const [asking, setAsking] = useState<ReviewGrantView | null>(null);

    if (!failed && grants.length === 0) return null;

    const handleDelete = async (grant: ReviewGrantView) => {
        setAsking(null);
        const result = await remove(grant.id);
        if (result.ok) toast.success(t('projects.review_grants.deleted'));
        else toast.error(result.code ? errorMsg(result.code) : t('projects.review_grants.delete_failed'));
    };

    return (
        <section className="flex flex-col gap-2" aria-labelledby="project-review-grants-title">
            <div className="flex items-center gap-2 mb-1">
                <KeyRound className="w-4 h-4 text-primary" />
                <h3 id="project-review-grants-title" className="text-xs font-black uppercase tracking-widest text-muted-foreground">
                    {t('projects.review_grants.title')}
                </h3>
            </div>
            <p className="text-xs text-muted-foreground leading-relaxed">{t('projects.review_grants.explain')}</p>
            {failed && <p className="text-xs text-destructive">{t('projects.review_grants.load_failed')}</p>}
            <ul className="flex flex-col gap-2">
                {grants.map((grant) => (
                    <GrantItem key={grant.id} grant={grant} onDelete={() => setAsking(grant)} />
                ))}
            </ul>
            <DeleteDialog grant={asking} onCancel={() => setAsking(null)} onConfirm={handleDelete} />
        </section>
    );
}

function GrantItem({ grant, onDelete }: { grant: ReviewGrantView; onDelete: () => void }) {
    const { t } = useTranslation();
    const { sessions } = useSessionList();
    const { handleSwitchSession } = useChat();
    const source = sessions.find((session) => session.id === grant.source_session_id);
    const title = source?.title || t('projects.project_sidebar_view.untitled_session');
    return (
        <li className="flex flex-col gap-2 rounded-xl border border-border bg-background p-3 text-xs">
            <blockquote className="max-h-40 overflow-y-auto whitespace-pre-wrap break-words border-l-2 border-primary/40 pl-2 text-foreground custom-scrollbar">
                {shown(grant.quote)}
            </blockquote>
            <p className="break-words text-muted-foreground">
                <span className="font-bold">{t('projects.review_grants.understood_as')}</span>{' '}
                {shown(grant.scope_text)}
            </p>
            <p className="text-muted-foreground">
                {t(grant.session_only ? 'projects.review_grants.this_session_only' : 'projects.review_grants.whole_project')}
                {' · '}
                {formatToTaipeiDate(grant.created_at)}
            </p>
            <div className="flex flex-col items-start gap-2">
                {source ? (
                    <Button
                        size="sm"
                        variant="ghost"
                        className="max-w-full px-0"
                        aria-label={t('projects.review_grants.open_source', { title })}
                        onClick={() => handleSwitchSession(source.id)}
                    >
                        <ExternalLink className="w-3.5 h-3.5 shrink-0" />
                        <span className="truncate">{title}</span>
                    </Button>
                ) : (
                    <span className="text-muted-foreground italic">{t('projects.review_grants.source_gone')}</span>
                )}
                <Button size="sm" variant="outline" className="self-end" onClick={onDelete}>
                    <Trash2 className="w-3.5 h-3.5" />
                    {t('projects.review_grants.delete')}
                </Button>
            </div>
        </li>
    );
}

interface DeleteDialogProps {
    grant: ReviewGrantView | null;
    onCancel: () => void;
    onConfirm: (grant: ReviewGrantView) => void;
}

function DeleteDialog({ grant, onCancel, onConfirm }: DeleteDialogProps) {
    const { t } = useTranslation();
    return (
        <Dialog open={grant !== null} onOpenChange={(open) => { if (!open) onCancel(); }}>
            <DialogContent className="w-full max-w-md space-y-4 rounded-2xl border border-border bg-card p-6 shadow-2xl">
                <DialogTitle className="text-lg font-black text-foreground">{t('projects.review_grants.confirm_title')}</DialogTitle>
                {grant && (
                    <blockquote className="max-h-40 overflow-y-auto whitespace-pre-wrap break-words border-l-2 border-primary/40 pl-2 text-sm custom-scrollbar">
                        {shown(grant.quote)}
                    </blockquote>
                )}
                <DialogDescription className="text-sm leading-relaxed text-foreground/80">{t('projects.review_grants.confirm_body')}</DialogDescription>
                <div className="flex justify-end gap-2">
                    <Button variant="outline" onClick={onCancel}>{t('projects.review_grants.keep')}</Button>
                    <Button variant="destructive" onClick={() => { if (grant) onConfirm(grant); }}>
                        {t('projects.review_grants.confirm')}
                    </Button>
                </div>
            </DialogContent>
        </Dialog>
    );
}
