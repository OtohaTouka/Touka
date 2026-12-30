"use client";

import { useTranslation } from 'react-i18next';
import type { TFunction } from 'i18next';
import type { ToolStep } from '@/lib/tree_history';
import { firstJsonObject, parseToolResult } from '@/lib/tool_result';
import { useRunningSubagents, useSubagentSession } from './RunningSubagentsContext';
import { SubagentSteps } from './SubagentSteps';

const SINGLE_TOOL = 'dispatch_subagent';
const GROUP_TOOL = 'dispatch_subagent_group';
/** 卡片上的目標只顯示前幾個字（和後端工作狀態回的一樣長）。 */
const GOAL_PREVIEW_CHARS = 80;
/** 沒給代號時後端登記的名字（回覆上方那一行也寫這個）。 */
const UNNAMED_LABEL = 'subagent';

interface CardItem {
  label: string;
  goal: string | null;
  /** 後端登記的工具編號：單一的是那一步的編號，群組是 `<編號>#<序號>`（從 1 起）。 */
  callId: string;
}

const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === 'object' && value !== null && !Array.isArray(value);
const text = (value: unknown): string | null => (typeof value === 'string' && value.trim() ? value : null);
/** 代號照後端的規則：數字轉成文字、前後空白拿掉，只有空白的當成沒給。 */
const labelText = (value: unknown): string | null =>
  typeof value === 'number' && value ? String(value) : text(value)?.trim() ?? null;

export function isSubagentStep(step: ToolStep): boolean {
  return step.tool === SINGLE_TOOL || step.tool === GROUP_TOOL;
}

const subtasksOf = (step: ToolStep): unknown[] => {
  const args = isRecord(step.args) ? step.args : {};
  return Array.isArray(args.subtasks) ? args.subtasks : [];
};

/** 後端登記這一步派出的子代理用的工具編號（工具組判斷「還有子代理在跑」也用它）。 */
export function subagentCallIds(step: ToolStep): string[] {
  if (step.tool === SINGLE_TOOL) return [step.id];
  if (step.tool === GROUP_TOOL) return subtasksOf(step).map((_, index) => `${step.id}#${index + 1}`);
  return [];
}

/** 從派工那一步的參數讀出每個子代理（代號照後端的規則：沒給是 subagent，群組是 sub1、sub2…）。 */
function cardItems(step: ToolStep): CardItem[] {
  const args = isRecord(step.args) ? step.args : {};
  const goal = (value: unknown) => text(value)?.slice(0, GOAL_PREVIEW_CHARS) ?? null;
  const callIds = subagentCallIds(step);
  if (step.tool === SINGLE_TOOL) {
    return [{ label: labelText(args.task_id) ?? UNNAMED_LABEL, goal: goal(args.goal), callId: callIds[0] }];
  }
  return subtasksOf(step).map((spec, index) => {
    const fields = isRecord(spec) ? spec : {};
    return { label: labelText(fields.task_id) ?? `sub${index + 1}`, goal: goal(fields.goal), callId: callIds[index] };
  });
}

/** 被擋下、核准被拒、參數不對、核准卡隨 Touka 重開結束：子代理沒有派出去，不畫卡片（那一列自己寫了原因）。 */
function neverDispatched(step: ToolStep): boolean {
  const kind = parseToolResult(step.result).kind;
  return step.blocked === true || step.notRun === true || kind === 'error' || kind === 'denied';
}

/** 背景跑、等它做完或等全部做完；結果還沒回來的單一派工不寫。 */
function describeMode(step: ToolStep, t: TFunction): string | null {
  if (step.tool === GROUP_TOOL) return t('chat.subagent.mode_group');
  const result = typeof step.result === 'string' ? firstJsonObject(step.result) : null;
  if (result?.dispatch_mode === 'in-process') return t('chat.subagent.mode_background');
  if (result?.dispatch_mode === 'in-process-sync') return t('chat.subagent.mode_sync');
  return null;
}

/** 一個子代理：代號、在跑還是在排隊、目標前幾個字，下面按開看它做了什麼。 */
function SubagentLine({ item, step }: { item: CardItem; step: ToolStep }) {
  const { t } = useTranslation();
  const sessionId = useSubagentSession();
  const row = useRunningSubagents().find(entry => entry.call_id === item.callId);
  const waiting = row?.waiting === true; // 舊後端沒有這個欄位：當成在跑
  const running = !!row && !waiting;
  return (
    <div>
      <div className="flex flex-wrap items-baseline gap-x-2">
        <span className="font-bold">{item.label}</span>
        {running && <span className="text-primary">{t('chat.subagent.running')}</span>}
        {waiting && <span className="text-muted-foreground">{t('chat.subagent.waiting')}</span>}
        {item.goal && <span className="min-w-0 break-words text-muted-foreground">{item.goal}</span>}
      </div>
      {/* 還在等人核准時沒有派出去：編號會重複的連線，這時查到的是上一次的紀錄。
          Touka 重開時正在派工的（結果不明，ADR-0364）不會再有進展，不算還在派出 */}
      {sessionId && step.status !== 'awaiting_approval' && (
        <SubagentSteps
          sessionId={sessionId}
          callId={item.callId}
          label={item.label}
          running={running}
          dispatching={waiting || (step.status === 'running' && step.resultUnknown !== true)}
          dispatchedAt={step.finishedAt}
        />
      )}
    </div>
  );
}

/** 派工那一步下面的子代理卡片（chat-readability A2 PR B；步驟是 ADR-0359 PR 3）。 */
export function SubagentCard({ step }: { step: ToolStep }) {
  const { t } = useTranslation();
  if (neverDispatched(step)) return null;
  const items = cardItems(step);
  const mode = describeMode(step, t);

  return (
    <div
      role="group"
      aria-label={t('chat.subagent.card_label')}
      className="ml-5 mt-1 flex flex-col gap-1 rounded-lg border border-border bg-muted/40 px-2.5 py-1.5 text-xs text-foreground"
    >
      {mode && <div className="text-muted-foreground">{mode}</div>}
      {step.tool === SINGLE_TOOL ? (
        items.map(item => <SubagentLine key={item.callId} item={item} step={step} />)
      ) : (
        <ul className="flex flex-col gap-0.5">
          {items.map(item => (
            <li key={item.callId}>
              <SubagentLine item={item} step={step} />
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
