"use client";

import { useEffect, useState } from "react";
import { fetchTouka, getActiveProxyUrl } from "@/lib/connections";
import { logSSOTError } from "@/lib/error_handler";
import type { EffortLevels } from "@/lib/types";

/** 這個模型（靈魂看它目前在用的）收哪些思考強度，低到高；不收就是空的。 */
export function useEffortLevels(model: string): string[] {
  const [levels, setLevels] = useState<string[]>([]);

  useEffect(() => {
    let stale = false;
    void (async () => {
      try {
        const res = await fetchTouka(getActiveProxyUrl(), `/v1/ui/effort-levels?model=${encodeURIComponent(model)}`);
        const found: Partial<EffortLevels> = res.ok ? await res.json() : {};
        if (!stale) setLevels(found.levels ?? []); // 少了這一欄也不能讓整個聊天區壞掉
      } catch (err) {
        logSSOTError(err, "useEffortLevels");
      }
    })();
    return () => { stale = true; };
  }, [model]);

  return levels;
}
