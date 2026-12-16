"use client";

import { useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { toast } from 'sonner';
import { ExternalLink, KeyRound, Trash2 } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Dialog, DialogContent, DialogDescription, DialogTitle, DialogTrigger } from '@/components/ui/dialog';
import { errorMsg } from '@/lib/error_handler';
import { useChat } from '@/lib/providers/ChatProvider';
import { useSessionList } from '@/lib/providers/SessionListProvider';
import { formatToTaipeiDate } from '@/lib/time_utils';
import type { ReviewGrantView } from '@/lib/types';
import { ANNOUNCEMENT_KEEP, showHiddenAndBlank } from '@/lib/visible_text';
import { useProjectReviewGrants, type ReviewGrantRemoval } from '@/hooks/useProjectReviewGrants';

const EMOJI_STYLE = '\ufe0f'; // 表情符號後面的樣式字元，標出來只會干擾
const LONG_GAP = /\n(?:[^\S\n]*\n){2,}/g; // 連著好幾行空白（含全形、不換行空白）：後面的字會被推到要捲動才看得到

/** 看不見或看起來是空白的字元標成跳脫碼，一長串空行縮成一行。 */
const shown = (text: string) => showHiddenAndBlank(text, ANNOUNCEMENT_KEEP + EMOJI_STYLE).replace(LONG_GAP, '\n\n');

/**
 * 專案的授權清單（ADR-0357）：審查員從專案主人說過的話記下「以後不用問」的事。
 * 人在這裡看每一筆的完整原話，也可以刪；新增只有審查員能做。沒有任何一筆就不佔位置。
 */
export default function ProjectReviewGrants({ projectId, refresh }: { projectId: string; refresh: number }) {
    const { t } = useTranslation();
    const { grants, failed, code, remove } = useProjectReviewGrants(projectId, refresh);
    const heading = useRef<HTMLHeadingElement>(null);

    if (!failed && grants.length === 0) return null;

    return (
        <section className="flex flex-col gap-2" aria-labelledby="project-review-grants-title">
            <div className="flex items-center gap-2 mb-1">
                <KeyRound className="w-4 h-4 text-primary" />
                <h3 ref={heading} tabIndex={-1} id="project-review-grants-title" className="text-xs font-black uppercase tracking-widest text-muted-foreground">
                    {t('projects.review_grants.title')}
                </h3>
            </div>
            <p className="text-xs text-muted-foreground leading-relaxed">{t('projects.review_grants.explain')}</p>
            {failed && (
                <p className="text-xs text-destructive">
                    {t('projects.review_grants.load_failed')}
                    {code && ` ${errorMsg(code)}`}
                </p>
            )}
            <ul className="flex flex-col gap-2">
                {grants.map((grant) => (
                    <GrantItem key={grant.id} grant={grant} remove={remove} onRemoved={() => heading.current?.focus()} />
                ))}
            </ul>
        </section>
    );
}

interface GrantItemProps {
    grant: ReviewGrantView;
    remove: (grantId: string) => Promise<ReviewGrantRemoval>;
    /** 那一筆要消失了：焦點交給這一區的標題，不要掉到頁面最前面。 */
    onRemoved: () => void;
}

function GrantItem({ grant, remove, onRemoved }: GrantItemProps) {
    const { t } = useTranslation();
    const { sessions } = useSessionList();
    const { handleSwitchSession } = useChat();
    const source = sessions.find((session) => session.id === grant.source_session_id);
    const title = source?.title || t('projects.project_sidebar_view.untitled_session');
    return (
        <li className="flex flex-col gap-2 rounded-xl border border-border bg-background p-3 text-xs">
            <GrantWords grant={grant} />
            <p className="text-muted-foreground">{formatToTaipeiDate(grant.created_at)}</p>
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
                <DeleteButton grant={grant} remove={remove} onRemoved={onRemoved} />
            </div>
        </li>
    );
}

/** 原話、審查員的理解與有效範圍；清單和確認視窗都用，兩筆原話一樣時才分得出是哪一筆。 */
function GrantWords({ grant }: { grant: ReviewGrantView }) {
    const { t } = useTranslation();
    return (
        <>
            <blockquote className="max-h-40 overflow-y-auto whitespace-pre-wrap break-words border-l-2 border-primary/40 pl-2 text-foreground custom-scrollbar">
                {shown(grant.quote)}
            </blockquote>
            <p className="break-words text-muted-foreground">
                <span className="font-bold">{t('projects.review_grants.understood_as')}</span>{' '}
                {shown(grant.scope_text)}
            </p>
            <p className="text-muted-foreground">
                {t(grant.session_only ? 'projects.review_grants.this_session_only' : 'projects.review_grants.whole_project')}
            </p>
        </>
    );
}

function DeleteButton({ grant, remove, onRemoved }: GrantItemProps) {
    const { t } = useTranslation();
    const [open, setOpen] = useState(false);
    const [busy, setBusy] = useState(false);

    const handleDelete = async () => {
        setOpen(false);
        setBusy(true);
        const result = await remove(grant.id);
        setBusy(false);
        if (result.ok) {
            onRemoved();
            toast.success(t('projects.review_grants.deleted'));
        } else {
            toast.error(result.code ? errorMsg(result.code) : t('projects.review_grants.delete_failed'));
        }
    };

    return (
        <Dialog open={open} onOpenChange={(next) => setOpen(next && !busy)}>
            <DialogTrigger asChild>
                <Button
                    size="sm"
                    variant="outline"
                    className="self-end"
                    aria-disabled={busy} // 不用 disabled：視窗關掉時焦點要還給這個按鈕
                    aria-label={t('projects.review_grants.delete_named', { scope: shown(grant.scope_text) })}
                >
                    <Trash2 className="w-3.5 h-3.5" />
                    {t('projects.review_grants.delete')}
                </Button>
            </DialogTrigger>
            <DialogContent className="w-full max-w-md space-y-4 rounded-2xl border border-border bg-card p-6 text-sm shadow-2xl">
                <DialogTitle className="text-lg font-black text-foreground">{t('projects.review_grants.confirm_title')}</DialogTitle>
                <GrantWords grant={grant} />
                <DialogDescription className="text-sm leading-relaxed text-foreground/80">{t('projects.review_grants.confirm_body')}</DialogDescription>
                <div className="flex justify-end gap-2">
                    <Button variant="outline" onClick={() => setOpen(false)}>{t('projects.review_grants.keep')}</Button>
                    <Button variant="destructive" onClick={handleDelete}>{t('projects.review_grants.confirm')}</Button>
                </div>
            </DialogContent>
        </Dialog>
    );
}
