// src/components/chat/AgentActivityStrip.tsx
"use client";

import { useTranslation } from 'react-i18next';
import { AgentProgress, ProgressMap } from '@/lib/tree_history';
import { describeProgress, GENERATION_FAILURE_KIND, TURN_SPEND_KIND } from '@/hooks/useProgress';
import { PROVIDER_WAIT_KIND } from '@/lib/chat/providerWait';
import { useLiveRole } from './PastMessageContext';
import {
  Activity,
  RefreshCw,
  Users,
  Sparkles,
  RotateCcw,
  Coins,
  Loader2,
  ShieldCheck,
  Layers,
  Wallet,
} from 'lucide-react';

interface AgentActivityStripProps {
  progress?: ProgressMap;
  /** 這一輪已經停了：「正在整理」不會再有結果，不畫。 */
  ended?: boolean;
}

function kindIcon(kind: string) {
  switch (kind) {
    case 'react_slots':
      return <Activity size={12} />;
    case 'repair':
      return <RefreshCw size={12} />;
    case 'group':
      return <Users size={12} />;
    case 'creation_stage':
      return <Sparkles size={12} />;
    case 'tool_retry':
      return <RotateCcw size={12} />;
    case 'token_usage':
      return <Coins size={12} />;
    case 'review_usage':
      return <ShieldCheck size={12} />;
    case TURN_SPEND_KIND:
      return <Wallet size={12} />;
    case 'compaction':
      return <Layers size={12} />;
    default:
      return <Loader2 size={12} className="animate-spin" />;
  }
}

/** 花費排在最後：本回合、審查員、整輪合計（審查在回合中間，事件比本回合的花費先到）。 */
const LAST_KINDS = ['token_usage', 'review_usage', TURN_SPEND_KIND];
const kindOrder = (kind: string) => LAST_KINDS.indexOf(kind);

/**
 * 「Agent 活動」strip：把結構化進度事件（ReAct 自主迴圈、終端自我修復、
 * 群聊 roster、創建流水線、工具重試）渲染成一排可掃視的狀態膠囊，
 * 讓使用者在 agent 進行複數行動時看得到「現在跑到哪、共幾步」。
 */
export function AgentActivityStrip({ progress, ended = false }: AgentActivityStripProps) {
  const { t } = useTranslation();
  const role = useLiveRole('status');
  const items: AgentProgress[] = progress
    ? Object.values(progress)
        .filter((p) => p.kind !== GENERATION_FAILURE_KIND && p.kind !== PROVIDER_WAIT_KIND)
        .filter((p) => !ended || p.kind !== 'compaction' || p.state === 'done' || p.state === 'failed')
        .sort((a, b) => kindOrder(a.kind) - kindOrder(b.kind))
    : [];
  if (items.length === 0) return null;

  return (
    // WCAG 4.1.3：agent 行動進度（ReAct 迴圈等）變化須讓螢幕閱讀器聽見
    <div
      role={role}
      className="flex flex-wrap items-center gap-1.5 my-2"
      data-testid="agent-activity-strip"
    >
      {items.map((p) => (
        <span
          key={p.kind}
          className="inline-flex items-center gap-1 rounded-full border border-primary/20 bg-primary/5 px-2 py-0.5 text-xs font-medium text-muted-foreground"
        >
          {kindIcon(p.kind)}
          {describeProgress(p, t)}
        </span>
      ))}
    </div>
  );
}
