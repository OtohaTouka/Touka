"use client";

import type { ReactNode } from 'react';
import { useTranslation } from 'react-i18next';
import { Play } from 'lucide-react';
import type { ToolStep } from '@/lib/tree_history';

interface InterruptedTurnNoticeProps {
  steps?: ToolStep[];
  /** 這則可以按「繼續」、而且現在可以按（不是群聊、不是舊家、沒有在送出）。 */
  showContinue: boolean;
  /** 底下已經有東西（按過「繼續」或已經打字）就不再提示「也可以直接打字」。 */
  showHint: boolean;
  onContinue: () => void;
}

/**
 * 被 Touka 重開打斷的那一輪（ADR-0364）：放在那則回覆上方，列出結果不明的步驟，可以按「繼續」
 * （ADR-0367）。不按也行，直接打字就照一般的下一則。
 */
export function InterruptedTurnNotice({ steps, showContinue, showHint, onContinue }: InterruptedTurnNoticeProps) {
  const { t } = useTranslation();
  const unknown = (steps ?? []).filter(step => step.resultUnknown === true);
  return (
    <div role="status" className="w-full rounded-xl border border-status-warning/30 bg-status-warning/10 px-3 py-2 text-sm space-y-1">
      <div className="font-bold text-status-warning">{t('chat.interrupted_turn.heading')}</div>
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
