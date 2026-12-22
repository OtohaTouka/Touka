/**
 * 子代理做了什麼（ADR-0359 PR 3）：讀取入口的回應 → 畫面用的形狀。
 * 步驟的內容後端沒有逐欄保證，壞的那一步丟掉；整份看不懂回 null（當成讀不到）。
 */
import type { SubagentRunResponse } from '@/lib/types';
import type { ToolStep } from '@/lib/tree_history';
import { parseTurnNoticeEvent, splitNotices, TURN_NOTICE_EVENT, type TurnNotice } from './turnNotices';

export interface SubagentRunView {
  state: SubagentRunResponse['state'];
  outcome: SubagentRunResponse['outcome'];
  startedAt: number | null;
  steps: ToolStep[];
  stepsDropped: number;
  /** 工具編號 → 那一列的灰字。 */
  notes: ReadonlyMap<string, readonly TurnNotice[]>;
  /** 不屬於任何一列的小提示（拒答、工具輪用完等）。 */
  otherNotes: readonly TurnNotice[];
  outputChars: number;
}

const STATES: readonly string[] = ['running', 'finished', 'none'] satisfies SubagentRunResponse['state'][];
const STEP_STATUSES: readonly string[] = ['awaiting_approval', 'running', 'success', 'error'] satisfies ToolStep['status'][];

const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === 'object' && value !== null && !Array.isArray(value);
const numberOr = <T,>(value: unknown, fallback: T): number | T =>
  typeof value === 'number' && Number.isFinite(value) ? value : fallback;

/** 只留畫面要用的欄位：審批與表單的資料不帶（子代理的步驟只能看）。 */
function parseStep(value: unknown): ToolStep | null {
  if (!isRecord(value) || typeof value.id !== 'string' || typeof value.tool !== 'string') return null;
  if (typeof value.status !== 'string' || !STEP_STATUSES.includes(value.status)) return null;
  return {
    id: value.id,
    tool: value.tool,
    args: value.args,
    status: value.status as ToolStep['status'],
    result: value.result,
    blocked: value.blocked === true,
    finishedAt: numberOr(value.finishedAt, undefined),
    durationMs: numberOr(value.durationMs, undefined),
  };
}

export function parseSubagentRun(body: unknown): SubagentRunView | null {
  if (!isRecord(body) || typeof body.state !== 'string' || !STATES.includes(body.state)) return null;
  if (!Array.isArray(body.steps) || !Array.isArray(body.notices)) return null;
  const steps = body.steps.map(parseStep).filter((step): step is ToolStep => step !== null);
  const notices = body.notices
    .map((notice) => (isRecord(notice) ? parseTurnNoticeEvent({ ...notice, type: TURN_NOTICE_EVENT }) : null))
    .filter((notice): notice is TurnNotice => notice !== null);
  const { byStep, toolNotes, dividers, warnings } = splitNotices(notices, new Set(steps.map((step) => step.id)));
  return {
    state: body.state as SubagentRunView['state'],
    outcome: (typeof body.outcome === 'string' ? body.outcome : null) as SubagentRunView['outcome'],
    startedAt: numberOr(body.started_at, null),
    steps,
    stepsDropped: numberOr(body.steps_dropped, 0),
    notes: byStep,
    otherNotes: [...toolNotes, ...dividers, ...warnings],
    outputChars: numberOr(body.output_chars, 0),
  };
}
