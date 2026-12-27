"use client";

import type { ReactNode } from 'react';
import { useTranslation } from 'react-i18next';
import { Play } from 'lucide-react';
import type { AgentProgress, ToolStep } from '@/lib/tree_history';
import type { SystemEnd } from '@/lib/chat/interruptedTurn';
import { formatUsd } from '@/hooks/useProgress';
import { useLiveRole } from './PastMessageContext';

/** 系統結束一輪的原因（ADR-0372）→ 標題；沒有原因（或不認得）就是 Touka 重開。 */
const HEADING_KEYS = new Map<unknown, string>([
  ['turn_time_limit', 'chat.interrupted_turn.heading_time_limit'],
  ['turn_spend_cap', 'chat.interrupted_turn.heading_spend_cap'],
  ['turn_buffer_full', 'chat.interrupted_turn.heading_buffer_full'],
  ['turn_signed_out', 'chat.interrupted_turn.heading_signed_out'],
  ['turn_provider_busy', 'chat.interrupted_turn.heading_provider_busy'],
  ['turn_provider_quota', 'chat.interrupted_turn.heading_provider_quota'],
] satisfies [SystemEnd, string][]);

interface InterruptedTurnNoticeProps {
  steps?: ToolStep[];
  /** 系統結束這一輪的原因；Touka 重開打斷的沒有。 */
  endedBy?: string;
  /** 這一輪的花費（progress.turn_spend）；分頁關著時存下的那則沒有。 */
  spend?: AgentProgress;
  /** 這則可以按「繼續」、而且現在可以按（不是群聊、不是舊家、沒有在送出）。 */
  showContinue: boolean;
  /** 底下已經有東西（按過「繼續」或已經打字）就不再提示「也可以直接打字」。 */
  showHint: boolean;
  onContinue: () => void;
}

/**
 * 還沒做完就停下的那一輪——Touka 重開（ADR-0364）或系統結束（ADR-0372）：放在那則回覆上方，
 * 寫明原因、列出結果不明的步驟，可以按「繼續」（ADR-0367）。不按也行，直接打字就照一般的下一則。
 */
export function InterruptedTurnNotice({
  steps, endedBy, spend, showContinue, showHint, onContinue,
}: InterruptedTurnNoticeProps) {
  const { t } = useTranslation();
  const role = useLiveRole('status');
  const unknown = (steps ?? []).filter(step => step.resultUnknown === true);
  return (
    <div role={role} className="w-full rounded-xl border border-status-warning/30 bg-status-warning/10 px-3 py-2 text-sm space-y-1">
      <div className="font-bold text-status-warning">{t(HEADING_KEYS.get(endedBy) ?? 'chat.interrupted_turn.heading')}</div>
      {endedBy === 'turn_spend_cap' && typeof spend?.cost === 'number' && typeof spend.cap === 'number' && (
        <div className="text-xs text-muted-foreground">
          {t('chat.interrupted_turn.spent', { cost: formatUsd(spend.cost), cap: formatUsd(spend.cap) })}
          {spend.estimated === true && <p>{t('chat.interrupted_turn.spent_estimated')}</p>}
        </div>
      )}
      {unknown.length > 0 && (
        <div className="text-xs text-muted-foreground">
          {t('chat.interrupted_turn.unknown_steps')}
          <ul className="list-disc pl-5">
            {unknown.map(step => <li key={step.id} className="break-words">{step.tool}</li>)}
          </ul>
        </div>
      )}
      {(showContinue || showHint) && (
        <div className="flex flex-wrap items-center gap-2">
          {showContinue && <ContinueButton onContinue={onContinue} />}
          {showHint && <span className="text-xs text-muted-foreground">{t('chat.interrupted_turn.continue_hint')}</span>}
        </div>
      )}
    </div>
  );
}

function ContinueButton({ onContinue }: { onContinue: () => void }) {
  const { t } = useTranslation();
  return (
    <button type="button" onClick={onContinue}
      className="inline-flex items-center gap-1 rounded-md border border-status-warning/40 px-2 py-1 text-xs font-bold text-status-warning hover:opacity-80">
      <Play size={11} />
      {t('chat.interrupted_turn.continue')}
    </button>
  );
}

interface ContinuePromptMarkerProps {
  retry: boolean;
  onContinue: () => void;
  /** 被打斷那則底下有好幾支（例如懸空後又直接打字）時的分支切換，沒有就不畫。 */
  branch?: ReactNode;
}

/** 伺服器寫的「繼續」提示那則：一行置中小字，不畫成你的泡泡、不給編輯；那一輪沒開始時可以再按。 */
export function ContinuePromptMarker({ retry, onContinue, branch }: ContinuePromptMarkerProps) {
  const { t } = useTranslation();
  return (
    <div className="flex w-full items-center justify-center gap-2 text-xs text-muted-foreground">
      <span>{t('chat.interrupted_turn.continued_marker')}</span>
      {retry && <ContinueButton onContinue={onContinue} />}
      {branch}
    </div>
  );
}
