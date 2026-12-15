import { useEffect, useState } from "react";
import { fetchTouka, getActiveProxyUrl } from "@/lib/connections";
import { getResponseErrorCode, logSSOTError } from "@/lib/error_handler";
import type { ErrorCode } from "@/lib/error_codes";
import type { ApprovalStatsResponse } from "@/lib/types";

export type ApprovalStatsDays = 7 | 30;

export type ApprovalStatsState =
  | { status: "loading" }
  | { status: "hidden" }                                // 不是人類管理員（401／403）：整塊不顯示
  | { status: "error"; code?: ErrorCode }              // 讀不到（503、網路，或要先完成本人驗證）
  | { status: "ready"; data: ApprovalStatsResponse };

// 這兩種 403 是「不是人類管理員」（含管理員代打）：整塊藏起來
const NOT_ADMIN: ReadonlySet<ErrorCode> = new Set<ErrorCode>(["AUTH_ADMIN_REQUIRED", "AUTH_PERMISSION_DENIED"]);

/**
 * 核准卡統計（ADR-0355）：只在統計頁開著時讀，切天數重讀。
 * 401、不是管理員的 403 把整塊藏起來；其他 403（例如要先完成本人驗證）顯示那個錯誤，不悄悄消失。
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
        if (res.status === 401) {
          setState({ status: "hidden" });
          return;
        }
        if (res.status === 403) {
          const code = await getResponseErrorCode(res);
          if (cancelled) return;
          setState(code === undefined || NOT_ADMIN.has(code) ? { status: "hidden" } : { status: "error", code });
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
