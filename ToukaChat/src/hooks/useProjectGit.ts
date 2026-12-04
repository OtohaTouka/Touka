"use client";
/**
 * 專案 git 畫面的資料（ADR-0341 PR 2，DIP：元件不直接打 API）。
 *
 * - 同一個網址同時只發一個請求：還在等的就共用同一份結果（頂列、側欄同時更新時不重疊）。
 * - 後端讀 git 的名額滿了回 429：`busy`，畫面保留上一次的結果、不重試。
 * - 不輪詢：換專案、回合結束、按重新整理時才讀。
 */
import { useCallback, useEffect, useRef, useState } from "react";
import { fetchTouka, getActiveProxyUrl } from "@/lib/connections";
import { getResponseDetailString, getResponseErrorCode, logSSOTError } from "@/lib/error_handler";
import { useChat } from "@/lib/providers/ChatProvider";
import type { GitDiffView, GitHeadView, GitStatusView } from "@/lib/types";

export type GitFailure = { ok: false; busy: boolean; code?: string; state?: string; reason?: string };
export type GitResult<T> = { ok: true; data: T } | GitFailure;

const inFlight = new Map<string, Promise<GitResult<unknown>>>();

async function readFailure(res: Response): Promise<GitFailure> {
  const code = await getResponseErrorCode(res);
  return {
    ok: false,
    busy: code === "PROJECT_GIT_BUSY",
    code,
    state: await getResponseDetailString(res, "state"),
    reason: await getResponseDetailString(res, "reason"),
  };
}

async function readGit<T>(path: string): Promise<GitResult<T>> {
  const res = await fetchTouka(getActiveProxyUrl(), path);
  if (!res.ok) return readFailure(res);
  return { ok: true, data: (await res.json()) as T };
}

/** 同一個網址還在等就共用；出錯（斷線）回 `ok: false` 並記下。 */
function getGit<T>(path: string): Promise<GitResult<T>> {
  const waiting = inFlight.get(path);
  if (waiting) return waiting as Promise<GitResult<T>>;
  const run = readGit<T>(path)
    .catch((error: unknown): GitFailure => {
      logSSOTError(error, "useProjectGit");
      return { ok: false, busy: false };
    })
    .finally(() => inFlight.delete(path));
  inFlight.set(path, run);
  return run;
}

function gitPath(projectId: string, tail: string): string {
  return `/v1/ui/projects/${encodeURIComponent(projectId)}/git${tail}`;
}

/** 一個檔的 diff：`base` 是 HEAD 或 40 位 commit 編號；`expect` 是之前看到的內容編號。 */
export function fetchGitDiff(
  projectId: string,
  path: string,
  options: { base?: string; expect?: string | null } = {},
): Promise<GitResult<GitDiffView>> {
  const query = new URLSearchParams({ path });
  if (options.base) query.set("base", options.base);
  if (options.expect) query.set("expect", options.expect);
  return getGit<GitDiffView>(gitPath(projectId, `/diff?${query.toString()}`));
}

/** 這段對話的一回合結束（送出中 → 沒在送）時加一；拿來當重新讀取的鍵。 */
export function useTurnEndKey(): number {
  const { isSending } = useChat();
  const [key, setKey] = useState(0);
  const wasSending = useRef(isSending);
  useEffect(() => {
    if (wasSending.current && !isSending) setKey((n) => n + 1);
    wasSending.current = isSending;
  }, [isSending]);
  return key;
}

/**
 * 頂列：分支與 HEAD；`busy` 時保留這個專案上一次的結果。沒有專案、或還沒讀到這個專案時是 null
 * （結果記著是哪個專案的，換專案後不會顯示上一個專案的分支）。
 */
export function useProjectGitHead(projectId: string | null | undefined, refreshKey: number): GitHeadView | null {
  const [found, setFound] = useState<{ projectId: string; head: GitHeadView } | null>(null);
  useEffect(() => {
    let live = true;
    if (!projectId) return;
    getGit<GitHeadView>(gitPath(projectId, "/head")).then((result) => {
      if (!live) return;
      if (result.ok) setFound({ projectId, head: result.data });
      else if (!result.busy) setFound(null);
    });
    return () => {
      live = false;
    };
  }, [projectId, refreshKey]);
  return found && found.projectId === projectId ? found.head : null;
}

export interface ProjectGitStatus {
  status: GitStatusView | null;
  loading: boolean;
  /** 上一次讀的時候名額滿了（畫面說「忙碌」，保留舊的結果）。 */
  busy: boolean;
  /** 上一次讀不了（權限、斷線）；有舊結果時照樣顯示舊的。 */
  failed: boolean;
  refresh: () => void;
}

/** 側欄的 git 區塊：換專案、`refreshKey` 改變或按 `refresh` 才讀。 */
export function useProjectGitStatus(projectId: string | null | undefined, refreshKey: number): ProjectGitStatus {
  const [status, setStatus] = useState<GitStatusView | null>(null);
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const [manual, setManual] = useState(0);
  const shownProject = useRef(projectId);

  useEffect(() => {
    let live = true;
    if (shownProject.current !== projectId) {
      shownProject.current = projectId;
      setStatus(null);
    }
    // eslint-disable-next-line react-hooks/set-state-in-effect -- 讀取中的標記跟著這次的請求
    setLoading(Boolean(projectId));
    if (!projectId) return;
    getGit<GitStatusView>(gitPath(projectId, "")).then((result) => {
      if (!live) return;
      setLoading(false);
      setBusy(!result.ok && result.busy);
      setFailed(!result.ok && !result.busy);
      if (result.ok) setStatus(result.data);
    });
    return () => {
      live = false;
    };
  }, [projectId, refreshKey, manual]);

  const refresh = useCallback(() => setManual((n) => n + 1), []);
  return { status, loading, busy, failed, refresh };
}
