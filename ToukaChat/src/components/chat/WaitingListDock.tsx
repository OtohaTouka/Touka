"use client";
/**
 * 「等你回來」清單（ADR-0374）：你不在時沒有做的事和原因，看完可以清掉。工具名稱與內容是靈魂寫的，
 * 一律當純文字顯示；不提供「再做一次」或放進輸入框，那會把它寫的字變成你說的話（禁令 64）。
 */
import { useId, useState } from 'react';
import { ChevronDown, ChevronRight } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { Button } from '@/components/ui/button';
import { useSending } from '@/hooks/useSending';
import { useWaitingList } from '@/hooks/useWaitingList';
import { formatToTaipeiTime } from '@/lib/time_utils';

const WHEN = { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit' } as const;
const COMMAND_TOOLS = ['execute_command', 'bash'];

/** `refocus`：按鈕跟著清單不見時，把掉了的焦點放到還在的地方。 */
export function WaitingListDock(
  { sessionId, revision, refocus }: { sessionId: string; revision: string | undefined; refocus: () => void },
) {
  const { t } = useTranslation();
  const { items, failed, clear } = useWaitingList(sessionId, revision);
  const [through, setThrough] = useState<number | null>(null); // 打開時最新那一筆；之後才多的看得到，但不清
  const expanded = through !== null;
  const { sending, send } = useSending('WaitingListDock:clear');
  const listId = useId();
  if (items.length === 0 && !failed) return null;
  const Chevron = expanded ? ChevronDown : ChevronRight;
  const title = items.length > 0 ? t('chat.waiting.title', { count: items.length }) : undefined;
  return (
    <section aria-label={title} className="rounded-xl border border-border bg-muted/30 px-3 py-2 text-sm">
      {failed && <p className="text-muted-foreground">{t('chat.waiting.read_failed')}</p>}
      {title && (
        <button
          type="button"
          aria-expanded={expanded}
          aria-controls={listId}
          onClick={() => setThrough(expanded ? null : items[0].id)}
          className="flex w-full items-center gap-2 text-left font-medium text-foreground"
        >
          <Chevron aria-hidden className="h-4 w-4 shrink-0 text-muted-foreground" />
          {title}
        </button>
      )}
      {title && expanded && (
        <div id={listId} className="space-y-2 pt-2">
          <p className="text-xs text-muted-foreground">{t('chat.waiting.note')}</p>
          <ul className="max-h-64 space-y-2 overflow-y-auto">
            {items.map(({ id, tool, preview, reason_code: reason, created_at: at }) => (
              <li key={id}>
                <p className="break-words font-mono text-foreground">
                  {COMMAND_TOOLS.includes(tool) ? t('chat.waiting.command') : tool}
                  {preview && `${t('chat.waiting.separator')}${preview}`}
                </p>
                <p className="flex flex-wrap gap-x-3 text-xs text-muted-foreground">
                  <span>{t(`chat.waiting.reason.${reason}`)}</span>
                  <span>{formatToTaipeiTime(at, WHEN)}</span>
                </p>
              </li>
            ))}
          </ul>
          <Button
            type="button"
            size="sm"
            variant="outline"
            disabled={sending}
            onClick={() => {
              const clearSeen = async () => {
                await clear(through);
                setThrough(null);
                refocus();
              };
              void send(clearSeen, t('chat.waiting.clear_failed'));
            }}
          >
            {t(sending ? 'chat.waiting.clearing' : 'chat.waiting.clear')}
          </Button>
        </div>
      )}
    </section>
  );
}
