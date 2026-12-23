"use client";

import { useState } from "react";
import { useTranslation } from "react-i18next";
import { ShieldCheck } from "lucide-react";
import { Button } from "@/components/ui/button";
import { useApprovalStats, type ApprovalStatsDays } from "@/hooks/useApprovalStats";
import { errorMsg } from "@/lib/error_handler";
import { formatToTaipeiDate } from "@/lib/time_utils";
import type {
  ApprovalStatsResponse,
  AutoAllowCode,
  BlockCode,
  CardOutcome,
  CardReason,
  CardSurface,
  GrantCode,
  HumanOnlyDetail,
  NotCountedSurface,
  ReviewCode,
  ReviewVerdict,
} from "@/lib/types";
import { SectionWrapper } from "./SectionWrapper";

const KEY = "sidebar.system_monitoring_view.approval_stats";

// 窮舉對照表（ADR-0355）：後端加碼時型別檢查會失敗，直到這裡與翻譯都補上
const OUTCOME_KEYS: Record<CardOutcome, string> = {
  approved: `${KEY}.outcome.approved`,
  rejected: `${KEY}.outcome.rejected`,
  timeout: `${KEY}.outcome.timeout`,
  closed: `${KEY}.outcome.closed`,
  stopped: `${KEY}.outcome.stopped`,
  queue_full: `${KEY}.outcome.queue_full`,
  card_unshowable: `${KEY}.outcome.card_unshowable`,
  isolation_unacknowledged: `${KEY}.outcome.isolation_unacknowledged`,
  isolation_incomplete: `${KEY}.outcome.isolation_incomplete`,
  lapsed: `${KEY}.outcome.lapsed`,
  card_stale: `${KEY}.outcome.card_stale`,
  abandoned: `${KEY}.outcome.abandoned`,
  other: `${KEY}.outcome.other`,
};
const REASON_KEYS: Record<CardReason, string> = {
  auto_review: `${KEY}.reason.auto_review`,
  policy: `${KEY}.reason.policy`,
  human_only: `${KEY}.reason.human_only`,
  hook: `${KEY}.reason.hook`,
};
const SURFACE_KEYS: Record<CardSurface, string> = {
  tool: `${KEY}.surface.tool`,
  verification_cmd: `${KEY}.surface.verification_cmd`,
};
const VERDICT_KEYS: Record<ReviewVerdict, string> = {
  allow: `${KEY}.verdict.allow`,
  escalate: `${KEY}.verdict.escalate`,
  deny: `${KEY}.verdict.deny`,
};
const GRANT_KEYS: Record<GrantCode, string> = {
  grant_created: `${KEY}.grant.grant_created`,
  grant_revoked: `${KEY}.grant.grant_revoked`,
  grant_exists: `${KEY}.grant.grant_exists`,
  grant_rejected: `${KEY}.grant.grant_rejected`,
};
// 第二批 A3：只有人能核准的原因、沒跳卡就被擋（舊終端通道）
const HUMAN_ONLY_DETAIL_KEYS: Record<HumanOnlyDetail, string> = {
  F1: `${KEY}.human_only_detail.F1`,
  F2: `${KEY}.human_only_detail.F2`,
  F3: `${KEY}.human_only_detail.F3`,
  F4: `${KEY}.human_only_detail.F4`,
  F5: `${KEY}.human_only_detail.F5`,
  F6: `${KEY}.human_only_detail.F6`,
  F7: `${KEY}.human_only_detail.F7`,
  F8: `${KEY}.human_only_detail.F8`,
  unisolated: `${KEY}.human_only_detail.unisolated`,
  eval: `${KEY}.human_only_detail.eval`,
  substitution: `${KEY}.human_only_detail.substitution`,
  variable: `${KEY}.human_only_detail.variable`,
  write_redirect: `${KEY}.human_only_detail.write_redirect`,
  other: `${KEY}.human_only_detail.other`,
};
const BLOCK_KEYS: Record<BlockCode, string> = {
  yolo_chained: `${KEY}.block.yolo_chained`,
  no_approval_channel: `${KEY}.block.no_approval_channel`,
  legacy_unisolated: `${KEY}.block.legacy_unisolated`,
};
// 沒問審查員就放行（ADR-0371：Auto 下只看不改的指令）
const AUTO_ALLOW_KEYS: Record<AutoAllowCode, string> = {
  readonly_command: `${KEY}.auto_allow.readonly_command`,
};
const NOT_COUNTED_KEYS: Record<NotCountedSurface, string> = {
  mcp_forms: `${KEY}.not_counted_surface.mcp_forms`,
  async_terminal: `${KEY}.not_counted_surface.async_terminal`,
  skill_install: `${KEY}.not_counted_surface.skill_install`,
  mcp_creation: `${KEY}.not_counted_surface.mcp_creation`,
  ide: `${KEY}.not_counted_surface.ide`,
  local_helper: `${KEY}.not_counted_surface.local_helper`,
};
const REVIEW_CODE_LABEL_KEYS: Record<ReviewCode, string> = {
  model: `${KEY}.review_code.model`,
  project_rules: `${KEY}.review_code.project_rules`,
  project_rules_unreadable: `${KEY}.review_code.project_rules_unreadable`,
  project_rules_failed: `${KEY}.review_code.project_rules_failed`,
  headless_terminal: `${KEY}.review_code.headless_terminal`,
  headless_tool: `${KEY}.review_code.headless_tool`,
  unconfigured: `${KEY}.review_code.unconfigured`,
  unwired: `${KEY}.review_code.unwired`,
  busy: `${KEY}.review_code.busy`,
  stopped: `${KEY}.review_code.stopped`,
  action_too_large: `${KEY}.review_code.action_too_large`,
  p7_breaker: `${KEY}.review_code.p7_breaker`,
  p7_breaker_total: `${KEY}.review_code.p7_breaker_total`,
  p7_no_parent_turn: `${KEY}.review_code.p7_no_parent_turn`,
  interjected: `${KEY}.review_code.interjected`,
  scope_changed: `${KEY}.review_code.scope_changed`,
  failed_timeout: `${KEY}.review_code.failed_timeout`,
  failed_unparseable: `${KEY}.review_code.failed_unparseable`,
  failed_other: `${KEY}.review_code.failed_other`,
  failed_not_sent: `${KEY}.review_code.failed_not_sent`,
  failed_unknown: `${KEY}.review_code.failed_unknown`,
  other: `${KEY}.review_code.other`,
};
export const APPROVAL_STATS_LABEL_MAPS = [
  OUTCOME_KEYS, REASON_KEYS, SURFACE_KEYS, VERDICT_KEYS, GRANT_KEYS, NOT_COUNTED_KEYS, REVIEW_CODE_LABEL_KEYS,
  HUMAN_ONLY_DETAIL_KEYS, BLOCK_KEYS, AUTO_ALLOW_KEYS,
] as const;

interface CountListProps<C extends string> {
  title: string;
  rows: { code: C; count: number }[];
  labels: Record<C, string>;
  testId: string;
}

function CountList<C extends string>({ title, rows, labels, testId }: CountListProps<C>) {
  const { t } = useTranslation();
  if (rows.length === 0) return null;
  return (
    <div data-testid={testId}>
      <p className="text-xs font-bold text-muted-foreground">{title}</p>
      <ul className="text-xs">
        {rows.map((row) => (
          <li key={row.code} className="flex justify-between gap-2">
            <span>{t(labels[row.code])}</span>
            <span className="font-mono">{row.count}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}

function StatsBody({ data }: { data: ApprovalStatsResponse }) {
  const { t } = useTranslation();
  const skipped = data.skipped_rows > 0 && (
    <p className="text-xs text-muted-foreground" data-testid="approval-stats-skipped">
      {t(`${KEY}.skipped_rows`, { count: data.skipped_rows })}
    </p>
  );
  const nothing = data.cards_total === 0 && data.reviews_total === 0
    && data.grants_by_code.length === 0 && data.blocks_by_code.length === 0
    && data.auto_allows_by_code.length === 0;
  if (nothing) {
    // 整份都讀不懂時也要看得到「有幾列沒算進來」，不能只說還沒有資料
    return (
      <div className="space-y-1">
        <p className="text-xs italic text-muted-foreground">{t(`${KEY}.no_data`)}</p>
        {skipped}
      </div>
    );
  }
  return (
    <div className="space-y-2">
      <p className="text-xs" data-testid="approval-stats-totals">
        {t(`${KEY}.cards_total`, { count: data.cards_total })}
        {" · "}
        {t(`${KEY}.reviews_total`, { count: data.reviews_total, asked: data.reviews_asked_model })}
      </p>
      {data.oldest_epoch !== null && (
        <p className="text-xs text-muted-foreground" data-testid="approval-stats-oldest">
          {t(`${KEY}.oldest`, { date: formatToTaipeiDate(data.oldest_epoch * 1000) })}
        </p>
      )}
      <CountList title={t(`${KEY}.by_reason`)} rows={data.by_reason} labels={REASON_KEYS} testId="approval-stats-reason" />
      <CountList title={t(`${KEY}.by_human_only_detail`)} rows={data.by_human_only_detail} labels={HUMAN_ONLY_DETAIL_KEYS} testId="approval-stats-human-only-detail" />
      <CountList title={t(`${KEY}.blocks_by_code`)} rows={data.blocks_by_code} labels={BLOCK_KEYS} testId="approval-stats-blocks" />
      <CountList title={t(`${KEY}.auto_allows_by_code`)} rows={data.auto_allows_by_code} labels={AUTO_ALLOW_KEYS} testId="approval-stats-auto-allows" />
      <CountList title={t(`${KEY}.by_review_code`)} rows={data.by_review_code} labels={REVIEW_CODE_LABEL_KEYS} testId="approval-stats-review-code" />
      <CountList title={t(`${KEY}.by_outcome`)} rows={data.by_outcome} labels={OUTCOME_KEYS} testId="approval-stats-outcome" />
      <CountList title={t(`${KEY}.by_surface`)} rows={data.by_surface} labels={SURFACE_KEYS} testId="approval-stats-surface" />
      <CountList title={t(`${KEY}.reviews_by_verdict`)} rows={data.reviews_by_verdict} labels={VERDICT_KEYS} testId="approval-stats-verdict" />
      <CountList title={t(`${KEY}.reviews_by_code`)} rows={data.reviews_by_code} labels={REVIEW_CODE_LABEL_KEYS} testId="approval-stats-reviews-code" />
      <CountList title={t(`${KEY}.grants_by_code`)} rows={data.grants_by_code} labels={GRANT_KEYS} testId="approval-stats-grants" />
      {data.top_tools.length > 0 && (
        <div data-testid="approval-stats-tools">
          <p className="text-xs font-bold text-muted-foreground">{t(`${KEY}.top_tools`)}</p>
          <ul className="text-xs">
            {data.top_tools.map((row) => (
              <li key={row.tool} className="flex justify-between gap-2">
                <span className="font-mono truncate">{row.tool}</span>
                <span className="font-mono">{row.count}</span>
              </li>
            ))}
          </ul>
        </div>
      )}
      {data.per_day.length > 0 && (
        <div data-testid="approval-stats-days">
          <p className="text-xs font-bold text-muted-foreground">{t(`${KEY}.per_day`)}</p>
          <ul className="text-xs">
            {data.per_day.map((row) => (
              <li key={row.date} className="flex justify-between gap-2">
                <span className="font-mono">{row.date}</span>
                <span className="font-mono">{row.count}</span>
              </li>
            ))}
          </ul>
        </div>
      )}
      {skipped}
      <p className="text-xs text-muted-foreground" data-testid="approval-stats-not-counted">
        {t(`${KEY}.not_counted`, { list: data.not_counted.map((s) => t(NOT_COUNTED_KEYS[s])).join(t(`${KEY}.list_separator`)) })}
      </p>
    </div>
  );
}

interface ApprovalStatsProps {
  isActive: boolean;
  isOpen: boolean;
  toggle: () => void;
}

/**
 * 核准卡統計（ADR-0355，只給人類管理員）：讀取放在含標題的元件，非管理員整塊（含標題）不顯示。
 */
export function ApprovalStats({ isActive, isOpen, toggle }: ApprovalStatsProps) {
  const { t } = useTranslation();
  const [days, setDays] = useState<ApprovalStatsDays>(7);
  const state = useApprovalStats(isActive, days);
  // 還沒確認能看之前（讀取中）也不畫：管理員代打會先閃一下標題才消失
  if (state.status === "hidden" || state.status === "loading") return null;

  return (
    <SectionWrapper title={t(`${KEY}.title`)} isOpen={isOpen} toggle={toggle} icon={<ShieldCheck className="w-4 h-4" />}>
      <div className="bg-background p-3 rounded-xl border border-border space-y-2" data-testid="approval-stats">
        <div className="flex gap-1">
          {([7, 30] as const).map((d) => (
            <Button key={d} size="sm" variant={d === days ? "default" : "outline"} onClick={() => setDays(d)}>
              {t(`${KEY}.days_${d}`)}
            </Button>
          ))}
        </div>
        {state.status === "error" && (
          <p className="text-xs text-status-error">{state.code ? errorMsg(state.code) : t(`${KEY}.unavailable`)}</p>
        )}
        {/* 換天數時舊數字留到新結果回來：按鈕已換、數字還沒換，要說一聲 */}
        {state.status === "ready" && state.data.days !== days && (
          <p className="text-xs italic text-muted-foreground" data-testid="approval-stats-loading">{t(`${KEY}.loading`)}</p>
        )}
        {state.status === "ready" && <StatsBody data={state.data} />}
      </div>
    </SectionWrapper>
  );
}
