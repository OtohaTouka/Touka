import { useState, useEffect, useCallback } from "react";
import { getActiveProxyUrl, fetchTouka } from "@/lib/connections";
import { getSystemEpoch } from "@/lib/time_utils";
import { logSSOTError } from "@/lib/error_handler";

export interface ProviderTokenStats {
  prompt_tokens?: number;
  completion_tokens?: number;
  cache_read_input_tokens?: number;
  cache_creation_input_tokens?: number;
  total_cost_usd?: number;
}

// 後端 /stats 回傳形狀：agent_id -> provider -> 累計用量（SSOT）。
export type TokenUsageMap = Record<string, Record<string, ProviderTokenStats>>;

// agent_id -> 用途（token_usage.json 的鍵）-> 近 7 天的快取命中率；沒有輸入是 null（ADR-0311）。
export type CacheHitRateMap = Record<string, Record<string, number | null>>;

// 子代理身分的開頭（和後端 presence.SUBAGENT_ID_PREFIX 一樣）：統計頁用它認出子代理。
export const SUBAGENT_ID_PREFIX = "__subagent_";

// 子代理是誰派的、做什麼（ADR-0342）：agent_id -> 派出時寫的 subagent.json。/stats 沒有回應模型，
// 形狀跟著後端 SubagentOrigin（無痕的只有派它的靈魂與時間）。
export interface SubagentOrigin {
  parent_agent_id: string;
  label: string | null;
  goal: string | null;
  started_at: number;
  incognito: boolean;
}

export type SubagentOriginMap = Record<string, SubagentOrigin>;

export interface PricingStatus {
  verified_at?: string;
  has_override?: boolean;
  estimated_models?: string[];
}

export interface DailyQuotaStats {
  daily_count: number;
  daily_max: number;
  remaining: number;
}

export interface BackgroundActivityItem {
  kind?: string;
  current?: number;
  total?: number;
  agent?: string;
}

// session_id -> 背景活動（如心跳脈衝進度）。
export type BackgroundActivityMap = Record<string, BackgroundActivityItem>;

// 換家交接失敗三次的紀錄（ADR-0307）。
export interface FailedHandover {
  agent?: string;
  old_session?: string;
  failures?: number;
  updated_at?: number;
}

// P5c：上次沒做完的事：當機/被強制關閉時殘留的背景心跳 in-flight 標記，與被重開打斷的網頁那一輪（ADR-0364）。
export interface InterruptedRun {
  /** heartbeat＝背景心跳；turn＝網頁那一輪（ADR-0364；只給那一輪的請求者本人，對話刪了、看不到了不列）。 */
  kind?: 'heartbeat' | 'turn';
  session_id?: string;
  agent?: string;
  total?: number;
  started_at?: number;
  /** 網頁那一輪：重開時結果不明的步數。 */
  steps_unknown?: number;
}

export interface SystemStats {
  latency: string;
  connected: boolean;
  activeModels: Array<{ id: string; owned_by: string }>;
  healthStats: { cpu_usage: number; memory_usage: number } | null;
  vaultHealth: Record<string, boolean> | null;
  tokenUsage: TokenUsageMap;
  subagents: SubagentOriginMap;
  cacheHitRates: CacheHitRateMap;
  pricing: PricingStatus | null;
  dailyQuota: DailyQuotaStats | null;
  backgroundActivity: BackgroundActivityMap;
  interruptedRuns: InterruptedRun[];
  failedHandovers: FailedHandover[];
  memStats: { memory_load: number; status: string } | null;
}

export function useSystemMonitoring(isActive: boolean) {
  const [stats, setStats] = useState<SystemStats>({
    latency: "...",
    connected: false,
    activeModels: [],
    healthStats: null,
    vaultHealth: null,
    tokenUsage: {},
    subagents: {},
    cacheHitRates: {},
    pricing: null,
    dailyQuota: null,
    backgroundActivity: {},
    interruptedRuns: [],
    failedHandovers: [],
    memStats: null,
  });

  const fetchData = useCallback(async () => {
    const proxyUrl = getActiveProxyUrl();
    const start = getSystemEpoch();

    try {
      const results = await Promise.allSettled([
        fetchTouka(proxyUrl, "/v1/health"),
        fetchTouka(proxyUrl, "/v1/models"),
        fetchTouka(proxyUrl, "/v1/system_health"),
        fetchTouka(proxyUrl, "/v1/memory/health"),
        fetchTouka(proxyUrl, "/v1/stats"),
        fetchTouka(proxyUrl, "/v1/memory/list"),
      ]);

      const lat = getSystemEpoch() - start;
      const newStats: Partial<SystemStats> = {};

      // 1. Health / Latency
      if (results[0].status === "fulfilled" && results[0].value.ok) {
        newStats.latency = `${lat}ms`;
        newStats.connected = true;
      } else {
        newStats.latency = "Error";
        newStats.connected = false;
      }

      // 2. Models
      if (results[1].status === "fulfilled" && results[1].value.ok) {
        const data = await results[1].value.json();
        newStats.activeModels = data.data || [];
      }

      // 3. System Health
      if (results[2].status === "fulfilled" && results[2].value.ok) {
        newStats.healthStats = await results[2].value.json();
      }

      // 4. Vault Health
      if (results[3].status === "fulfilled" && results[3].value.ok) {
        newStats.vaultHealth = await results[3].value.json();
      }

      // 5. Token Stats
      if (results[4].status === "fulfilled" && results[4].value.ok) {
        const data = await results[4].value.json();
        newStats.tokenUsage = data.token_usage || {};
        newStats.subagents = data.subagents || {};
        newStats.cacheHitRates = data.cache_hit_rates || {};
        newStats.pricing = data.pricing || null;
        newStats.dailyQuota = data.daily_quota || null;
        newStats.backgroundActivity = data.background_activity || {};
        // 網頁那一輪（kind=turn）也列：通知對它顯示「開啟對話」，不是心跳的「重新觸發」（ADR-0367）
        newStats.interruptedRuns = (data.interrupted_runs || []) as InterruptedRun[];
        newStats.failedHandovers = data.failed_handovers || [];
      }

      // 6. Memory List (for count)
      if (results[5].status === "fulfilled" && results[5].value.ok) {
        const data = await results[5].value.json();
        newStats.memStats = {
          memory_load: data.memories?.length || 0,
          status: "Connected",
        };
      }

      setStats((prev) => ({ ...prev, ...newStats }));
    } catch (error) {
      logSSOTError(error, "useSystemMonitoring:fetchData");
      setStats((prev) => ({ ...prev, connected: false, latency: "Error" }));
    }
  }, []);

  useEffect(() => {
    if (!isActive) return;

    // 使用非同步方式啟動初始獲取，避免在渲染週期內同步觸發 setState (Cascading Render)
    const initFetch = async () => {
      await fetchData();
    };
    initFetch();

    const interval = setInterval(fetchData, 8000);
    return () => clearInterval(interval);
  }, [isActive, fetchData]);

  return stats;
}
