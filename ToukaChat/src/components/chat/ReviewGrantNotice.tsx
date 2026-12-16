"use client";

import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { KeyRound } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { GrantItem } from '@/components/projects/ProjectReviewGrants';
import { useProjectReviewGrants } from '@/hooks/useProjectReviewGrants';
import type { TurnNotice } from '@/lib/chat/turnNotices';
import { errorMsg } from '@/lib/error_handler';
import { showWords } from '@/lib/visible_text';

/**
 * 審查員記下或取消一筆授權的提示（ADR-0357）。提示只存原話的前 300 字；
 * 記下的可以展開，從清單取完整原話、直接刪掉。
 */
export function ReviewGrantNotice({ notice }: { notice: TurnNotice }) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const { project_id, grant_id, scope, quote, quote_cut } = notice.params;
  return (
    <div className="flex flex-col items-start gap-1 rounded-md border border-primary/40 bg-primary/10 px-3 py-1.5 text-foreground">
      <p className="flex items-start gap-1.5 break-words font-bold">
        <KeyRound className="mt-0.5 w-3.5 h-3.5 shrink-0 text-primary" />
        {t(`chat.turn_notice.${notice.kind}`, { scope: showWords(String(scope)) })}
      </p>
      <p className="whitespace-pre-wrap break-words text-muted-foreground">
        {t('chat.turn_notice.review_grant_quote', { quote: showWords(String(quote)) })}
        {quote_cut === 1 && ` ${t('chat.turn_notice.review_grant_cut')}`}
      </p>
      {notice.kind === 'review_grant_created' && (
        <Button size="sm" variant="ghost" className="px-0" aria-expanded={open} onClick={() => setOpen(!open)}>
          {t('chat.turn_notice.review_grant_open')}
        </Button>
      )}
      {open && <GrantDetail projectId={String(project_id)} grantId={String(grant_id)} />}
    </div>
  );
}

function GrantDetail({ projectId, grantId }: { projectId: string; grantId: string }) {
  const { t } = useTranslation();
  const { grants, failed, ready, code, remove } = useProjectReviewGrants(projectId, 0);
  const grant = grants.find((item) => item.id === grantId);
  if (grant) return <ul className="w-full"><GrantItem grant={grant} remove={remove} onRemoved={() => {}} /></ul>;
  if (!ready) return null;
  return (
    <p role="status" className="text-muted-foreground">
      {failed
        ? `${t('chat.turn_notice.review_grant_unreadable')} ${code ? errorMsg(code) : ''}`
        : t('chat.turn_notice.review_grant_gone')}
    </p>
  );
}
