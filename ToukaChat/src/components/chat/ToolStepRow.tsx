// src/components/chat/ToolStepRow.tsx
"use client";

import { useState, useMemo, type ReactNode } from 'react';
import { useTranslation } from "react-i18next";
import type { TFunction } from "i18next";
import { ToolStep } from '@/lib/tree_history';
import { parseToolResult } from '@/lib/tool_result';
import { formatToTaipeiTime } from '@/lib/time_utils';
import type { TurnNotice } from '@/lib/chat/turnNotices';
import { programFolder, refusalKey, waitsAtHelper } from '@/lib/chat/localProgram';
import { ToolApprovalCard } from './ToolApprovalCard';
import { McpInteractionCard } from './McpInteractionCard';
import { describeOldPhoto, OldPhoto, oldPhotoRef } from './OldPhoto';
import { cn } from '@/lib/utils';
import {
  Ban,
  CheckCircle2,
  AlertCircle,
  ShieldAlert,
  ShieldQuestion,
  Loader2,
  ChevronDown,
  ChevronRight,
  Terminal,
  Database,
  Wrench,
  FileText,
  Globe,
  Brain,
  Code
} from 'lucide-react';

// HAX G11（H3）：對記憶／檔案庫工具，從既有 args 萃取「使用了哪些記憶」的簡述（純前端、唯讀解析）。
const MEMORY_TOOL = /memory|vault|recall|記憶/i;
function describeMemoryAccess(step: ToolStep): string | null {
  if (!MEMORY_TOOL.test(step.tool)) return null;
  const a = step.args;
  if (!a || typeof a !== 'object') return null;
  const rec = a as Record<string, unknown>;
  const str = (k: string) => (typeof rec[k] === 'string' ? (rec[k] as string).trim() : '');
  const tags = Array.isArray(rec.tags) ? (rec.tags as unknown[]).filter((t) => typeof t === 'string') : [];
  const desc =
    str('query') ||
    str('content') ||
    str('path') ||
    (tags.length ? (tags as string[]).map((t) => `#${t}`).join(' ') : '') ||
    str('action');
  // 截斷至 40 字：足以辨識「用了哪些記憶」（透明化），同時限制敏感內容在 UI 的曝光。
  return desc ? desc.slice(0, 40) : null;
}

const MS_PER_SECOND = 1000;
const SECONDS_PER_MINUTE = 60;
const FINISH_TIME_FORMAT: Intl.DateTimeFormatOptions = { hour: 'numeric', minute: '2-digit', second: '2-digit' };

/** chat-readability A2：耗時——不到一秒寫毫秒、不到一分鐘寫到小數一位的秒，再長寫分秒。 */
function formatDuration(ms: number, t: TFunction): string {
  if (ms < MS_PER_SECOND) return t('chat.tool_step_tracker.duration_ms', { value: Math.round(ms) });
  const seconds = ms / MS_PER_SECOND;
  if (seconds < SECONDS_PER_MINUTE) return t('chat.tool_step_tracker.duration_s', { value: seconds.toFixed(1) });
  const whole = Math.round(seconds);
  return t('chat.tool_step_tracker.duration_min', {
    minutes: Math.floor(whole / SECONDS_PER_MINUTE), seconds: whole % SECONDS_PER_MINUTE,
  });
}

/** 完成時間與耗時（舊資料沒有就不顯示）。 */
function describeTiming(step: ToolStep, t: TFunction): string | null {
  const parts: string[] = [];
  if (typeof step.finishedAt === 'number') {
    parts.push(t('chat.tool_step_tracker.finished_at', { time: formatToTaipeiTime(step.finishedAt, FINISH_TIME_FORMAT) }));
  }
  if (typeof step.durationMs === 'number') parts.push(formatDuration(step.durationMs, t));
  return parts.length ? parts.join(' · ') : null;
}

/**
 * 這一列要顯示的灰字：完成時間已經寫在列上時，這個工具的計時那句不再重複。
 * 名字不同的照列（編號撞號時，另一個工具只剩這句看得到）。
 */
function rowNotes(step: ToolStep, notes: readonly TurnNotice[] | undefined): readonly TurnNotice[] {
  if (!notes) return [];
  if (typeof step.finishedAt !== 'number') return notes;
  return notes.filter(n => n.kind !== 'tool_finished' || n.params.tool !== step.tool);
}

interface ToolStepRowProps {
  step: ToolStep;
  notes?: readonly TurnNotice[];
  /** 列下面的卡片（派工那一步的子代理卡片），由外面給：卡片裡也用這個元件，互相匯入會繞成一圈。 */
  card?: ReactNode;
  /** 只看：不畫審批卡與表單（子代理的步驟，ADR-0359）。 */
  readOnly?: boolean;
}

/** 一個工具步驟：狀態、工具名、參數開頭、耗時，按開看結果。 */
export function ToolStepRow({ step, notes, card, readOnly = false }: ToolStepRowProps) {
  const { t } = useTranslation();
  const [isOpen, setIsOpen] = useState(false);

  // P3：解析結構化封套（P1/P2）→決定顯示狀態；denied 由 error_class=permission_denied 判定。
  // H3：awaiting_approval＝統一審批卡待決（黃）——批准後 tool_start 就地升級 running。
  const parsed = useMemo(() => parseToolResult(step.result), [step.result]);
  // ADR-0364：Touka 重開時正在跑的步驟（重開後合併回來）不再轉圈，標成結果不明；
  // 還在等核准的，核准卡隨重開結束，標成沒有執行（不是一張按不了、一直閃的核准卡）。
  const displayStatus =
    step.resultUnknown === true
      ? 'unknown'
      : step.notRun === true
      ? 'not_run'
      : step.status === 'awaiting_approval'
      ? 'awaiting'
      : waitsAtHelper(step)
      ? 'at_helper'
      : step.status === 'running'
        ? 'running'
        : parsed.kind === 'denied'
          ? 'denied'
          : parsed.kind === 'error' || step.status === 'error'
            ? 'error'
            : 'success';

  // 停在等人：網頁的核准卡，或小幫手的視窗
  const forPerson = displayStatus === 'awaiting' || displayStatus === 'at_helper';

  const getIcon = () => {
    if (forPerson) return <ShieldQuestion className="text-status-warning animate-pulse" size={14} />;
    if (displayStatus === 'running') return <Loader2 className="animate-spin text-primary" size={14} />;
    if (displayStatus === 'unknown') return <AlertCircle className="text-status-warning" size={14} />;
    if (displayStatus === 'not_run') return <Ban size={14} />;
    if (displayStatus === 'denied') return <ShieldAlert className="text-status-warning" size={14} />;
    if (displayStatus === 'error') return <AlertCircle className="text-status-error" size={14} />;
    return <CheckCircle2 className="text-status-success" size={14} />;
  };

  const containerColorClass =
    forPerson || displayStatus === 'denied' || displayStatus === 'unknown'
      ? 'text-status-warning'
      : displayStatus === 'error'
        ? 'text-status-error'
        : 'text-muted-foreground';

  const getToolIcon = (name: string) => {
    const n = name.toLowerCase();
    if (n.includes('bash') || n.includes('terminal')) return <Terminal size={12} />;
    if (n.includes('search') || n.includes('google')) return <Globe size={12} />;
    if (n.includes('memory') || n.includes('database') || n.includes('vault')) return <Database size={12} />;
    if (n.includes('read') || n.includes('file') || n.includes('list')) return <FileText size={12} />;
    if (n.includes('investigator') || n.includes('speculate')) return <Brain size={12} />;
    if (n.includes('edit') || n.includes('replace') || n.includes('write')) return <Code size={12} />;
    return <Wrench size={12} />;
  };

  // P2b：執行中若已有 live 輸出（streamed result）也允許展開即時觀看
  const canExpand = !!step.result;
  const memoryAccess = describeOldPhoto(step, t) ?? describeMemoryAccess(step);
  // 沒跑成的才有 errorClass；跑了但失敗的照樣寫在哪個資料夾
  const folder = step.blocked || parsed.errorClass ? null : programFolder(step);
  const refused = refusalKey(step.tool, parsed.reason);
  const timing = describeTiming(step, t);
  const shownNotes = rowNotes(step, notes);

  return (
    <div className={cn(
      "overflow-hidden transition-all duration-200",
      containerColorClass
    )}>
      {/* WCAG 2.1.1/4.1.2（A2）：展開列改 button 語意（鍵盤可達＋aria-expanded）；
          不可展開時 disabled（不提供假互動） */}
      <button
        type="button"
        disabled={!canExpand}
        aria-expanded={canExpand ? isOpen : undefined}
        className={cn(
          "flex items-center gap-2 py-1 px-0 w-full text-left bg-transparent select-none text-xs font-medium",
          canExpand
            ? "cursor-pointer hover:text-primary transition-colors rounded focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary"
            : "cursor-default"
        )}
        onClick={() => canExpand && setIsOpen(!isOpen)}
      >
        {getIcon()}
        {/* 窄畫面時間換到第二行：排同一行會把工具名稱擠到看不見 */}
        <div className="flex flex-wrap items-center gap-x-1.5 flex-1 min-w-0 sm:flex-nowrap">
          {getToolIcon(step.tool)}
          <span className="min-w-0 flex-1 truncate uppercase tracking-wider font-black opacity-80 sm:flex-initial">
            {displayStatus === 'unknown'
              ? t('chat.tool_step_tracker.status.result_unknown')
              : displayStatus === 'not_run'
              ? t('chat.tool_step_tracker.status.not_run')
              : step.status === 'awaiting_approval'
              ? t('chat.tool_step_tracker.status.awaiting_approval')
              : displayStatus === 'at_helper'
              ? t('chat.local_program.waiting')
              : step.status === 'running'
                ? t('chat.tool_step_tracker.status.calling')
                : step.blocked
                  ? t('chat.tool_step_tracker.status.not_run')
                  : t('chat.tool_step_tracker.status.called')}{t('chat.tool_step_tracker.label_tool_separator')}{step.tool}
          </span>
          {memoryAccess && (
            <span
              className={cn(
                "inline-flex items-center gap-1 rounded bg-primary/10 px-1.5 py-0.5 text-xs font-bold text-primary",
                oldPhotoRef(step) ? "min-w-0 wrap-anywhere" : "shrink-0", // 對話名稱可能很長：換行，不切掉
              )}
              title={t('chat.tool_step_tracker.memory_used_title', { access: memoryAccess })}
            >
              <Database size={10} className="shrink-0" />
              {t('chat.tool_step_tracker.memory_badge', { access: memoryAccess })}
            </span>
          )}
          {folder && (
            <span className="min-w-0 truncate rounded bg-primary/10 px-1.5 py-0.5 text-xs font-bold text-primary">
              {t('chat.local_program.folder', { folder })}
            </span>
          )}
          {!!step.args && !oldPhotoRef(step) && (
            <span className={cn("text-xs opacity-40 truncate font-mono hidden sm:inline", folder && "flex-1")}>
              {JSON.stringify(step.args).slice(0, 100)}
            </span>
          )}
          {timing && <span className="shrink-0 basis-full tabular-nums opacity-60 sm:ml-auto sm:basis-auto">{timing}</span>}
        </div>
        {canExpand && (
          <div className="opacity-40">
            {isOpen ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
          </div>
        )}
      </button>

      {card}

      {refused && <p className="ml-5 text-xs break-words">{t(refused)}</p>}

      {shownNotes.length > 0 && (
        <ul className="ml-5 flex flex-col gap-0.5 text-xs text-muted-foreground">
          {shownNotes.map((notice, index) => (
            <li key={index} className="whitespace-pre-wrap break-words">
              {t(`chat.turn_notice.${notice.kind}`, notice.params)}
            </li>
          ))}
        </ul>
      )}

      {/* H3：待決審批 → 內嵌審批卡（批准/拒絕/倒數）；解算後收斂為狀態徽章。
          看顯示狀態不看原始 status：Touka 重開時還在等的（notRun，ADR-0364）不再畫能按的卡 */}
      {!readOnly && step.approval && (displayStatus === 'awaiting' || step.approval.decision) && (
        <ToolApprovalCard step={step} />
      )}
      {!readOnly && step.interaction && (displayStatus === 'awaiting' || step.interaction.decision) && (
        <McpInteractionCard step={step} />
      )}

      {isOpen && displayStatus === 'success' && oldPhotoRef(step) && <OldPhoto messageRef={oldPhotoRef(step)!} />}
      {isOpen && !!step.result && (
        <div className="mt-1 border rounded-lg border-border bg-muted/50 max-h-64 overflow-y-auto custom-scrollbar">
          {parsed.kind === 'raw' ? (
            // 純文字（bash markdown／legacy）：維持原樣顯示
            <div className="p-2.5 font-mono text-xs leading-tight break-all whitespace-pre-wrap opacity-80">
              {parsed.raw}
            </div>
          ) : (
            // P3：結構化封套→渲染人話（message／建議／變更片段），不外顯原始 JSON
            <div className="p-2.5 text-xs leading-snug opacity-90 flex flex-col gap-1.5">
              {parsed.message && <div className="break-words font-medium">{parsed.message}</div>}
              {parsed.suggestion && (
                <div className="break-words text-muted-foreground">
                  <span className="font-bold">{t('chat.tool_step_tracker.suggestion_label')}</span>
                  {parsed.suggestion}
                </div>
              )}
              {parsed.preview && (
                <pre className="m-0 rounded bg-black/10 p-1.5 font-mono break-all whitespace-pre-wrap opacity-80">
                  {parsed.preview}
                </pre>
              )}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
