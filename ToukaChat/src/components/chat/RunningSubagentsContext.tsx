"use client";

import { createContext, useContext, type ReactNode } from 'react';
import type { RunningSubagentActivity } from '@/lib/types';
import { useSessionActivity } from '@/lib/providers/SessionActivityProvider';

const NONE: readonly RunningSubagentActivity[] = [];

/**
 * 開著的這段對話還在跑的子代理（chat-readability A2 PR B）：`RunningSubagentsScope` 從工作狀態放進來，
 * 回覆上方的「目前 N 個」、子代理卡片與工具組讀它（卡片用工具編號對上）。
 */
export const RunningSubagentsContext = createContext<readonly RunningSubagentActivity[]>(NONE);

export function useRunningSubagents(): readonly RunningSubagentActivity[] {
  return useContext(RunningSubagentsContext);
}

/**
 * 包住訊息列表：工作狀態每 8 秒更新時只有這一層重畫（`children` 是同一份，ChatArea 與列表不跟著重畫）；
 * 內容沒變時陣列也是同一個，讀它的元件不重畫。
 */
export function RunningSubagentsScope({ sessionId, children }: { sessionId: string; children: ReactNode }) {
  const { subagentsOf } = useSessionActivity();
  return <RunningSubagentsContext.Provider value={subagentsOf(sessionId)}>{children}</RunningSubagentsContext.Provider>;
}
