"use client";

import { createContext, useContext } from 'react';
import type { RunningSubagentActivity } from '@/lib/types';

const NONE: readonly RunningSubagentActivity[] = [];

/**
 * 開著的這段對話還在跑的子代理（chat-readability A2 PR B）：ChatArea 從工作狀態放進來，
 * 回覆上方的「目前 N 個」與子代理卡片讀它（卡片用工具編號對上）。
 */
export const RunningSubagentsContext = createContext<readonly RunningSubagentActivity[]>(NONE);

export function useRunningSubagents(): readonly RunningSubagentActivity[] {
  return useContext(RunningSubagentsContext);
}
