"use client";
/**
 * 最新訊息下面的背景指令（ADR-0363 PR 2b）：還沒結束的逐條列出，每條一個「停止」；沒有就不顯示。
 * 10 分鐘內結束的也列，標成功或失敗、沒有停止（ADR-0365）。
 * 指令與輸出是程式寫的，一律當純文字顯示（後端已遮金鑰、截短）。
 */
import { useState } from 'react';
import { CheckCircle2, Clock, Loader2, Square, XCircle } from 'lucide-react';
import { toast } from 'sonner';
import { useTranslation } from 'react-i18next';
import { useBackgroundCommands } from '@/hooks/useBackgroundCommands';
import { logSSOTError } from '@/lib/error_handler';
import { useSessionActivity } from '@/lib/providers/SessionActivityProvider';
import { formatToTaipeiTime } from '@/lib/time_utils';
import type { BackgroundCommand } from '@/lib/types';

const CLOCK = { hour: '2-digit', minute: '2-digit' } as const;
type TFunction = ReturnType<typeof useTranslation>['t'];

const isFinished = ({ status }: BackgroundCommand) => status === 'succeeded' || status === 'failed';

/** 一條的狀態文字：還沒結束的看開始時間，結束的看結束時間與結束碼。 */
function statusText(t: TFunction, row: BackgroundCommand): string {
  const time = formatToTaipeiTime(row.finished_at ?? row.started_at, CLOCK);
  if (row.status === 'succeeded') return t('chat.commands.succeeded', { time });
  if (row.status !== 'failed') return t(`chat.commands.${row.status}`, { time });
  return row.exit_code === null
    ? t('chat.commands.failed', { time })
    : t('chat.commands.failed_code', { time, code: row.exit_code });
}

function StatusIcon({ status }: { status: BackgroundCommand['status'] }) {
  const shape = 'mt-0.5 h-4 w-4 shrink-0';
  if (status === 'running') return <Loader2 aria-hidden className={`${shape} animate-spin text-primary`} />;
  if (status === 'succeeded') return <CheckCircle2 aria-hidden className={`${shape} text-status-success`} />;
  if (status === 'failed') return <XCircle aria-hidden className={`${shape} text-status-error`} />;
  return <Clock aria-hidden className={`${shape} text-muted-foreground`} />;
}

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
  const unfinished = commands.filter(row => !isFinished(row)).length;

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
        {unfinished > 0 ? t('chat.commands.count', { count: unfinished }) : t('chat.commands.recent_title')}
      </p>
      <ul className="max-h-64 space-y-2 overflow-y-auto border-t border-border px-3 py-2">
        {commands.map(row => (
          <CommandRow
            key={row.execution_id}
            row={row}
            stopping={stopping.includes(row.execution_id)}
            onStop={() => { void onStop(row.execution_id); }}
          />
        ))}
      </ul>
    </section>
  );
}

/** 一條指令；結束的沒有停止鈕（ADR-0365）。 */
function CommandRow({ row, stopping, onStop }: { row: BackgroundCommand; stopping: boolean; onStop: () => void }) {
  const { t } = useTranslation();
  const { command, status, last_line: lastLine } = row;
  return (
    <li className="flex items-start gap-2">
      <StatusIcon status={status} />
      <div className="min-w-0 flex-1">
        <p className="truncate font-mono text-foreground" title={command}>{command}</p>
        <p className="truncate text-xs text-muted-foreground" title={lastLine ?? undefined}>
          {statusText(t, row)}
          {lastLine && `${t('chat.commands.separator')}${lastLine}`}
        </p>
      </div>
      {!isFinished(row) && (
        <button
          type="button"
          disabled={stopping}
          aria-label={t('chat.commands.stop_one', { command })}
          onClick={onStop}
          className="inline-flex shrink-0 items-center gap-1 rounded px-2 py-0.5 text-xs text-muted-foreground hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary disabled:opacity-50"
        >
          <Square aria-hidden size={12} />
          {t(stopping ? 'chat.commands.stopping' : 'chat.commands.stop')}
        </button>
      )}
    </li>
  );
}
