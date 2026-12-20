"use client";
/**
 * 最新訊息下面的背景指令（ADR-0363 PR 2b）：還沒結束的逐條列出，每條一個「停止」；沒有就不顯示。
 * 指令與輸出是程式寫的，一律當純文字顯示（後端已遮金鑰、截短）。
 */
import { useState } from 'react';
import { Clock, Loader2, Square } from 'lucide-react';
import { toast } from 'sonner';
import { useTranslation } from 'react-i18next';
import { useBackgroundCommands } from '@/hooks/useBackgroundCommands';
import { logSSOTError } from '@/lib/error_handler';
import { useSessionActivity } from '@/lib/providers/SessionActivityProvider';
import { formatToTaipeiTime } from '@/lib/time_utils';

const CLOCK = { hour: '2-digit', minute: '2-digit' } as const;

/** 工作狀態說這段對話有，才掛上清單；沒有了或換對話就整個丟掉，不會先畫出舊的。 */
export function BackgroundCommandsDock({ sessionId }: { sessionId: string }) {
  const polled = useSessionActivity().commandsOf(sessionId);
  return polled === null ? null : <CommandList key={sessionId} sessionId={sessionId} polled={polled} />;
}

function CommandList({ sessionId, polled }: { sessionId: string; polled: number }) {
  const { t } = useTranslation();
  const { commands, stop } = useBackgroundCommands(sessionId, polled);
  const [stopping, setStopping] = useState<readonly string[]>([]);
  if (commands.length === 0) return null;

  const onStop = async (id: string) => {
    setStopping(ids => [...ids, id]);
    try {
      await stop(id);
    } catch (error) {
      logSSOTError(error, 'BackgroundCommandsDock:stop');
      toast.error(t('chat.commands.stop_failed'));
    } finally {
      setStopping(ids => ids.filter(each => each !== id));
    }
  };

  return (
    <section aria-label={t('chat.commands.title')} className="rounded-xl border border-border bg-muted/30 text-sm">
      <p aria-live="polite" className="px-3 py-2 font-medium text-foreground">
        {t('chat.commands.count', { count: commands.length })}
      </p>
      <ul className="max-h-64 space-y-2 overflow-y-auto border-t border-border px-3 py-2">
        {commands.map(({ execution_id: id, command, status, started_at: startedAt, last_line: lastLine }) => (
          <li key={id} className="flex items-start gap-2">
            {status === 'running'
              ? <Loader2 aria-hidden className="mt-0.5 h-4 w-4 shrink-0 animate-spin text-primary" />
              : <Clock aria-hidden className="mt-0.5 h-4 w-4 shrink-0 text-muted-foreground" />}
            <div className="min-w-0 flex-1">
              <p className="truncate font-mono text-foreground" title={command}>{command}</p>
              <p className="truncate text-xs text-muted-foreground" title={lastLine ?? undefined}>
                {t(`chat.commands.${status}`, { time: formatToTaipeiTime(startedAt, CLOCK) })}
                {lastLine && `${t('chat.commands.separator')}${lastLine}`}
              </p>
            </div>
            <button
              type="button"
              disabled={stopping.includes(id)}
              aria-label={t('chat.commands.stop_one', { command })}
              onClick={() => { void onStop(id); }}
              className="inline-flex shrink-0 items-center gap-1 rounded px-2 py-0.5 text-xs text-muted-foreground hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary disabled:opacity-50"
            >
              <Square aria-hidden size={12} />
              {t(stopping.includes(id) ? 'chat.commands.stopping' : 'chat.commands.stop')}
            </button>
          </li>
        ))}
      </ul>
    </section>
  );
}
