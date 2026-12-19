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

/** 開著的是哪一段對話（子代理卡片讀步驟用，ADR-0359）；不在訊息列表裡是 null。 */
export const SubagentSessionContext = createContext<string | null>(null);

export function useSubagentSession(): string | null {
  return useContext(SubagentSessionContext);
}

/**
 * 工具組給裡面的東西用：有人在裡面按開了什麼，工具組就當成使用者選了打開，子代理結束時不自己收起來
 * （不然正在讀的內容會跟著不見，ADR-0359）。
 */
export const KeepToolGroupOpenContext = createContext<() => void>(() => {});

export function useKeepToolGroupOpen(): () => void {
  return useContext(KeepToolGroupOpenContext);
}

/**
 * 包住訊息列表：工作狀態每 8 秒更新時只有這一層重畫（`children` 是同一份，ChatArea 與列表不跟著重畫）；
 * 內容沒變時陣列也是同一個，讀它的元件不重畫。
 */
export function RunningSubagentsScope({ sessionId, children }: { sessionId: string; children: ReactNode }) {
  const { subagentsOf } = useSessionActivity();
  return (
    <SubagentSessionContext.Provider value={sessionId}>
      <RunningSubagentsContext.Provider value={subagentsOf(sessionId)}>{children}</RunningSubagentsContext.Provider>
    </SubagentSessionContext.Provider>
  );
}
