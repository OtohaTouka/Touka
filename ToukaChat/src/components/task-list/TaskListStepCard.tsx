"use client";
/**
 * 右欄任務清單的一步（ADR-0343 PR 4）。清單是模型寫的，一律當純文字：產出路徑只是文字，不放連結、
 * 不可點（存檔只擋 `..` 與絕對路徑，`javascript:` 這類字串照樣存得進去）。
 */
import { memo, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { cn } from '@/lib/utils';
import type { TaskListView } from '@/lib/types';
import { TaskStatusIcon } from './TaskStatusIcon';

type Step = TaskListView['tasks'][number];

const muted = 'text-xs text-muted-foreground';
const plain = 'whitespace-pre-wrap break-words';
const code = 'block whitespace-pre-wrap break-all rounded bg-muted px-2 py-1 font-mono text-xs text-foreground';
/** 後端 `REVIEW_STATES`：只有這幾個走翻譯，其他照原字串顯示、不經過 `t()`（原文可能長得像翻譯語法）。 */
const REVIEW_STATES = new Set([
  'EVIDENCE_COLLECTING', 'REVIEWING', 'REVISING', 'APPROVED', 'APPROVED_LOW_CONFIDENCE', 'BLOCKED_FOR_HUMAN',
]);

function StepReason({ step }: { step: Step }) {
  const { t } = useTranslation();
  const blocked = step.status === 'BLOCKED';
  const text = blocked ? (step.blocker_detail || step.reason) : step.status === 'FAILED' ? step.reason : null;
  if (!text) return null;
  return (
    <div className={muted}>
      <p>{t(blocked ? 'task_list.step.blocked_reason' : 'task_list.step.failed_reason')}</p>
      <p className={cn(plain, 'text-foreground')}>{text}</p>
    </div>
  );
}

function StepArtifacts({ step }: { step: Step }) {
  const { t } = useTranslation();
  const others = step.artifact_refs ?? [];
  if (!step.artifact_ref && others.length === 0) return null;
  return (
    <div className="space-y-1">
      {step.artifact_ref && (
        <div>
          <p className={muted}>{t('task_list.step.artifact')}</p>
          <code className={code}>{step.artifact_ref}</code>
        </div>
      )}
      {others.length > 0 && (
        <div>
          <p className={muted}>{t('task_list.step.artifacts')}</p>
          <ul className="space-y-1">
            {others.map((path, index) => <li key={`${index}-${path}`}><code className={code}>{path}</code></li>)}
          </ul>
        </div>
      )}
    </div>
  );
}

function StepTestLog({ log }: { log: string }) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  return (
    <div>
      <button type="button" onClick={() => setOpen(!open)} aria-expanded={open} className="text-xs text-primary hover:underline">
        {t(open ? 'task_list.step.hide_test_log' : 'task_list.step.show_test_log')}
      </button>
      {open && <pre className={cn(code, 'mt-1 max-h-64 overflow-y-auto')}>{log}</pre>}
    </div>
  );
}

export const TaskListStepCard = memo(function TaskListStepCard({ step }: { step: Step }) {
  const { t } = useTranslation();
  const dependencies = step.dependencies ?? [];
  const review = step.review_status;
  return (
    <li className={cn(
      'space-y-2 rounded-xl border p-3',
      step.status === 'DOING' ? 'border-primary/40 bg-primary/5' : 'border-border bg-background',
    )}>
      <div className="flex items-start gap-2">
        <TaskStatusIcon status={step.status} className="mt-0.5" />
        <div className="min-w-0 flex-1 space-y-1">
          <p className={cn(muted, 'font-mono')}>{step.id}</p>
          <p className={cn(plain, 'text-sm', step.status === 'DONE' ? 'text-muted-foreground' : 'text-foreground')}>
            {step.description}
          </p>
          {dependencies.length > 0 && (
            <p className={muted}>{t('task_list.step.dependencies', { ids: dependencies.join(', ') })}</p>
          )}
          <StepReason step={step} />
          {step.review_required && (
            <p className={muted}>
              {review ? t('task_list.step.review_label') : t('task_list.step.review_required')}
              {review && <span className="ml-1">{REVIEW_STATES.has(review) ? t(`task_list.review.${review}`) : review}</span>}
            </p>
          )}
        </div>
      </div>
      {step.verification_cmd && (
        <div>
          <p className={muted}>{t('task_list.step.verification_cmd')}</p>
          <code className={code}>{step.verification_cmd}</code>
        </div>
      )}
      {step.test_log && <StepTestLog log={step.test_log} />}
      <StepArtifacts step={step} />
    </li>
  );
});
