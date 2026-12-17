"use client";

import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { ChevronDown, ChevronRight } from 'lucide-react';
import { loadSubagentOutput, useSubagentRun } from '@/hooks/useSubagentRun';
import { logSSOTError } from '@/lib/error_handler';
import type { TurnNotice } from '@/lib/chat/turnNotices';
import type { ToolStep } from '@/lib/tree_history';
import type { SubagentOutputResponse } from '@/lib/types';
import { useKeepToolGroupOpen } from './RunningSubagentsContext';
import { ToolStepRow } from './ToolStepRow';

/** 紀錄比派工那一步晚開始這麼久，就是同一個編號後來又派了一次（背景派工本來就會晚一點點）。 */
const REPLACED_AFTER_MS = 60_000;
const TOGGLE = 'flex items-center gap-1 text-left text-muted-foreground hover:text-foreground transition-colors';

function Chevron({ open }: { open: boolean }) {
  const Icon = open ? ChevronDown : ChevronRight;
  return <Icon className="h-3 w-3 shrink-0" />;
}

/** 報讀器列出按鈕時分得出是哪一個子代理的：畫面上的字後面加代號。 */
function useNamed(label: string): (shown: string) => string {
  const { t } = useTranslation();
  return (shown) => `${shown}${t('chat.subagent.separator')}${label}`;
}

interface FullOutputProps {
  sessionId: string;
  callId: string;
  label: string;
  chars: number;
}

/** 「完整輸出（N 字）」：按開才讀；太長沒有全部保存時寫明。 */
function FullOutput({ sessionId, callId, label, chars }: FullOutputProps) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const [output, setOutput] = useState<SubagentOutputResponse | null>(null);
  const [failed, setFailed] = useState(false);
  const named = useNamed(label);
  const title = t('chat.subagent.output', { count: chars });

  const toggle = async () => {
    setOpen(!open);
    if (open || output) return;
    setFailed(false);
    try {
      const loaded = await loadSubagentOutput(sessionId, callId);
      setOutput(loaded);
      setFailed(!loaded);
    } catch (error) {
      logSSOTError(error, 'SubagentSteps:output');
      setFailed(true);
    }
  };

  const content = () => {
    if (failed) return t('chat.subagent.output_failed');
    if (!output) return t('chat.subagent.loading');
    return output.state === 'finished' ? output.text : t('chat.subagent.no_record'); // 剛好過期
  };

  return (
    <div>
      <button type="button" className={TOGGLE} aria-expanded={open} aria-label={named(title)} onClick={() => { void toggle(); }}>
        <Chevron open={open} />
        {title}
      </button>
      {open && (
        <div className="mt-1 max-h-64 overflow-y-auto custom-scrollbar rounded-lg border border-border bg-muted/50 p-2.5">
          {output?.cut && <p className="mb-1 text-muted-foreground">{t('chat.subagent.output_cut')}</p>}
          <div className="whitespace-pre-wrap break-words">{content()}</div>
        </div>
      )}
    </div>
  );
}

/** 一個步驟。子代理已經結束（逾時、被停）而它還沒有結果的，寫沒有做完，不再轉圈。 */
function Step({ step, notes, over }: { step: ToolStep; notes?: readonly TurnNotice[]; over: boolean }) {
  const { t } = useTranslation();
  const unfinished = over && (step.status === 'running' || step.status === 'awaiting_approval');
  return (
    <ToolStepRow
      step={unfinished ? { ...step, status: 'error' } : step}
      notes={notes}
      card={unfinished && <p className="ml-5 text-xs text-muted-foreground">{t('chat.subagent.step_unfinished')}</p>}
      readOnly
    />
  );
}

interface SubagentStepsProps {
  sessionId: string;
  callId: string;
  /** 代號：一張卡片有好幾個子代理時，按鈕要分得出來。 */
  label: string;
  running: boolean;
  /** 派工那一步還沒結束：群組裡排隊的還沒有紀錄，不是紀錄不見了。 */
  dispatching?: boolean;
  /** 派工那一步完成的時間（epoch 毫秒）；紀錄晚很多才開始，就是被同編號的新派工蓋掉了。 */
  dispatchedAt?: number;
}

/**
 * 子代理做了什麼（ADR-0359 PR 3）：步驟、怎麼結束的、完整輸出。開合規則和工具組一樣：還在跑時自己打開、
 * 跑完自己收起；使用者按過就照使用者的，在裡面按開了什麼（步驟、完整輸出）也算。只能看，沒有審批卡。
 */
export function SubagentSteps({ sessionId, callId, label, running, dispatching = false, dispatchedAt }: SubagentStepsProps) {
  const { t } = useTranslation();
  const [chosen, setChosen] = useState<boolean | null>(null);
  const open = chosen ?? running;
  const keepGroupOpen = useKeepToolGroupOpen();
  const named = useNamed(label);
  // 排隊中的也要一直讀：它可能在兩次工作狀態之間、或分頁看不見時就跑完，`running` 從沒變過
  const { view, failed } = useSubagentRun(sessionId, callId, open, running || dispatching);
  const replaced = !!view?.startedAt && !!dispatchedAt && view.startedAt - dispatchedAt > REPLACED_AFTER_MS;

  const message = () => {
    if (!view) return t(failed ? 'chat.subagent.read_failed' : 'chat.subagent.loading');
    if (view.state === 'none') return t(running || dispatching ? 'chat.subagent.not_started' : 'chat.subagent.no_record');
    if (replaced) return t('chat.subagent.replaced');
    return null;
  };
  const note = open ? message() : null;
  const over = view?.state === 'finished';
  // 收起來就不再讀：還在跑時記下的步數會過時，不寫
  const count = view && !replaced && (open || over) ? view.steps.length + view.stepsDropped : 0;
  const title = count > 0 ? t('chat.subagent.steps_counted', { count }) : t('chat.subagent.steps');
  const choose = (next: boolean) => {
    setChosen(next);
    if (next) keepGroupOpen();
  };

  return (
    <div className="mt-0.5">
      <button type="button" className={TOGGLE} aria-expanded={open} aria-label={named(title)} onClick={() => choose(!open)}>
        <Chevron open={open} />
        {title}
      </button>
      {note && <p className="ml-4 text-muted-foreground">{note}</p>}
      {open && !note && view && (
        <div className="ml-1 flex flex-col gap-1 border-l-2 border-primary/20 pl-3" onClickCapture={() => choose(true)}>
          {view.steps.map((step, index) => (
            <Step key={`${step.id}:${index}`} step={step} notes={view.notes.get(step.id)} over={over} />
          ))}
          {view.steps.length === 0 && (
            <p className="text-muted-foreground">{t(over ? 'chat.subagent.no_steps' : 'chat.subagent.no_steps_yet')}</p>
          )}
          {view.stepsDropped > 0 && (
            <p className="text-muted-foreground">{t('chat.subagent.steps_dropped', { count: view.stepsDropped })}</p>
          )}
          {view.otherNotes.map((notice, index) => (
            <p key={index} className="text-muted-foreground">{t(`chat.turn_notice.${notice.kind}`, notice.params)}</p>
          ))}
          {view.outcome && <p>{t(`chat.subagent.outcome_${view.outcome}`)}</p>}
          {failed && <p className="text-muted-foreground">{t('chat.subagent.read_failed')}</p>}
          {view.outputChars > 0 && <FullOutput sessionId={sessionId} callId={callId} label={label} chars={view.outputChars} />}
        </div>
      )}
    </div>
  );
}
