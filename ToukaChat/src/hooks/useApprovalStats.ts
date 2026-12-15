import { useEffect, useState } from "react";
import { fetchTouka, getActiveProxyUrl } from "@/lib/connections";
import { logSSOTError } from "@/lib/error_handler";
import type { ApprovalStatsResponse } from "@/lib/types";

export type ApprovalStatsDays = 7 | 30;

export type ApprovalStatsState =
  | { status: "loading" }
  | { status: "hidden" }                                // 不是人類管理員（401／403）：整塊不顯示
  | { status: "error" }                                 // 讀不到（503 或網路）：顯示「稍後再試」
  | { status: "ready"; data: ApprovalStatsResponse };

/**
 * 核准卡統計（ADR-0355）：只在統計頁開著時讀，切天數重讀。
 * 非管理員收到 401／403 就把整塊藏起來，不顯示錯誤。
 */
export function useApprovalStats(isActive: boolean, days: ApprovalStatsDays): ApprovalStatsState {
  const [state, setState] = useState<ApprovalStatsState>({ status: "loading" });

  useEffect(() => {
    if (!isActive) return;
    let cancelled = false;
    (async () => {
      try {
        const res = await fetchTouka(getActiveProxyUrl(), `/v1/stats/approvals?days=${days}`);
        if (cancelled) return;
        if (res.status === 401 || res.status === 403) {
          setState({ status: "hidden" });
          return;
        }
        if (!res.ok) {
          setState({ status: "error" });
          return;
        }
        const data = (await res.json()) as ApprovalStatsResponse;
        if (!cancelled) setState({ status: "ready", data });
      } catch (e) {
        logSSOTError(e, "useApprovalStats:load");
        if (!cancelled) setState({ status: "error" });
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [isActive, days]);

  return state;
}
