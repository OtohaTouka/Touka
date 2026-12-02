import { useTranslation } from "react-i18next";
import type { TFunction } from "i18next";
import {
  SUBAGENT_ID_PREFIX,
  type SubagentOriginMap,
  type TokenUsageMap,
} from "@/hooks/useSystemMonitoring";

interface TokenUsageProps {
  tokenUsage: TokenUsageMap;
  /** 子代理是誰派的、做什麼（chat-readability A2 PR B）；沒有的子代理顯示「舊紀錄」。 */
  subagents?: SubagentOriginMap;
}

const NO_SUBAGENTS: SubagentOriginMap = {};

/** 子代理寫成「派它的：X・目標」（無痕只寫誰派的）；其他身分照舊用 ID。 */
function subagentName(agent: string, subagents: SubagentOriginMap, t: TFunction): string | null {
  // 只看自己的欄位：名字剛好是 constructor 這類內建屬性的靈魂不能被當成子代理
  const origin = Object.hasOwn(subagents, agent) ? subagents[agent] : undefined;
  if (!origin) {
    return agent.toLowerCase().startsWith(SUBAGENT_ID_PREFIX) ? t("sidebar.token_usage.subagent_legacy") : null;
  }
  const parent = origin.parent_agent_id;
  if (origin.incognito) return t("sidebar.token_usage.subagent_incognito", { parent });
  const what = origin.goal ?? origin.label ?? agent;
  return t("sidebar.token_usage.subagent", { parent, what });
}

/**
 * 累計 Token 面板：消費後端 /stats 的巢狀形狀（agent -> provider -> 用量），
 * 每個 agent 顯示「總 token（prompt+completion 跨 provider 加總）· 估算成本」。
 */
export function TokenUsage({ tokenUsage, subagents = NO_SUBAGENTS }: TokenUsageProps) {
  const { t } = useTranslation();
  const fmt = new Intl.NumberFormat("en-US");
  const agents = Object.entries(tokenUsage || {});

  return (
    <div className="bg-background p-3 rounded-xl border border-border space-y-2">
      {agents.map(([agent, providers]) => {
        const stats = Object.values(providers || {});
        const totalTokens = stats.reduce(
          (sum, p) => sum + (p.prompt_tokens ?? 0) + (p.completion_tokens ?? 0),
          0,
        );
        const totalCost = stats.reduce((sum, p) => sum + (p.total_cost_usd ?? 0), 0);
        const subagent = subagentName(agent, subagents, t);
        return (
          <div key={agent} className="flex items-center justify-between text-xs gap-2">
            {subagent ? (
              <span className="font-bold text-muted-foreground truncate" title={agent}>{subagent}</span>
            ) : (
              <span className="font-bold text-muted-foreground uppercase truncate">{agent}</span>
            )}
            <span className="font-mono text-primary font-bold whitespace-nowrap">
              {fmt.format(totalTokens)}
              <span className="text-muted-foreground font-normal"> tok · ${totalCost.toFixed(4)}</span>
            </span>
          </div>
        );
      })}
      {agents.length === 0 && (
        <p className="text-xs italic text-muted-foreground">No usage recorded</p>
      )}
    </div>
  );
}
