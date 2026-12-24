"use client";

import React, { createContext, useContext, useState, useCallback, useEffect, useRef } from "react";
import { Project } from "../types";
import { getActiveProxyUrl, fetchTouka } from "../connections";
import { logSSOTError } from "@/lib/error_handler";

interface ProjectContextType {
  /** 專案清單只有這一份：專案頁、側欄分組、頂列都讀它；存檔或刪除後呼叫 `refreshProjects`。 */
  projects: Project[];
  /** 第一次讀完之前（重抓時不會回到 true，畫面不閃）。 */
  isLoading: boolean;
  refreshProjects: () => Promise<void>;
}

const ProjectContext = createContext<ProjectContextType | undefined>(undefined);

export function ProjectProvider({ children }: { children: React.ReactNode }) {
  const [projects, setProjects] = useState<Project[]>([]);
  const [isLoading, setIsLoading] = useState(true);
  // 比已經放上去的新才收（`SessionListProvider` 的 listOrder 同款）：連刪兩個時晚到的舊回應不能把舊清單
  // 放回來；後送的失敗時，先送的成功照收
  const order = useRef({ sent: 0, applied: 0 });

  const refreshProjects = useCallback(async () => {
    const turn = ++order.current.sent;
    try {
      const proxyUrl = getActiveProxyUrl();
      const res = await fetchTouka(proxyUrl, '/v1/ui/projects/list');
      // fetchTouka 不會對非 2xx 丟例外；錯誤的 body 是合法 JSON 物件，放進去畫面的 map 會壞掉
      if (!res.ok) throw new Error(`projects/list failed: HTTP ${res.status}`);
      const data: unknown = await res.json();
      if (turn <= order.current.applied) return;
      order.current.applied = turn;
      setProjects(Array.isArray(data) ? data : []);
    } catch (e) {
      // 讀不到時留著上一份
      logSSOTError(e, "ProjectProvider:refreshProjects");
    } finally {
      if (turn === order.current.sent) setIsLoading(false);
    }
  }, []);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- 掛載時載入專案清單（非同步 setState 屬預期）
    refreshProjects();
    // ADR-0153（同族自癒）：認證狀態變動後重探。修「/login 無卡首探 401 → 專案分組
    // 退化『未知專案』→ 登入後不重抓」；換帳號重登入亦重抓＝關閉跨帳號殘留清單。
    // 只在登入狀態翻轉時發（AgentProvider 同款）：前一個身分的清單不留到新的回來
    const handleAuthChanged = () => {
      order.current.applied = order.current.sent; // 還在路上的是前一個身分的：都不收
      setProjects([]);
      setIsLoading(true);
      refreshProjects();
    };
    window.addEventListener('touka_auth_changed', handleAuthChanged);
    return () => window.removeEventListener('touka_auth_changed', handleAuthChanged);
  }, [refreshProjects]);

  return (
    <ProjectContext.Provider value={{ projects, isLoading, refreshProjects }}>
      {children}
    </ProjectContext.Provider>
  );
}

/** 只要重抓清單的地方用；外面沒有 `ProjectProvider` 時是 `undefined`。 */
export const useRefreshProjects = () => useContext(ProjectContext)?.refreshProjects;

export function useProjects() {
  const context = useContext(ProjectContext);
  if (!context) throw new Error("useProjects must be used within ProjectProvider");
  return context;
}
