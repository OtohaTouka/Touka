"use client";
/**
 * 專案 git 畫面的資料（ADR-0341 PR 2，DIP：元件不直接打 API）。
 *
 * - 這個分頁的 git 請求排成一條、一次一個（後端每個人同時只能有一個讀取：換專案時新專案排在舊的
 *   後面，不會撞到 429；回合結束時頂列與側欄一起要讀也一樣）。每個請求最多等 20 秒（含送出前
 *   續期 token 那段：時間到就不等，佇列照樣往下走）。
 * - 還在排隊、沒開始的同一個網址就共用；已經開始的不共用（它可能看不到剛改的檔），排一個新的。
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

/** 還沒開始的請求（鍵：代理位址＋網址）。 */
const waiting = new Map<string, Promise<GitResult<unknown>>>();
/** 排在最後的請求（鍵：代理位址）。 */
const queues = new Map<string, Promise<unknown>>();
/** 一個請求最多等多久（後端讀 git 的時限 10 秒加上傳輸）：卡住的連線不會讓整條佇列停住。 */
export const GIT_REQUEST_TIMEOUT_MS = 20_000;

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

async function read<T>(proxy: string, path: string, signal: AbortSignal): Promise<GitResult<T>> {
  const res = await fetchTouka(proxy, path, { signal });
  if (!res.ok) return readFailure(res);
  return { ok: true, data: (await res.json()) as T };
}

/** 時間到就當成讀不了並取消請求；`fetchTouka` 送出前的等待（續期 token）不看 signal，也不等它。 */
async function readGit<T>(proxy: string, path: string): Promise<GitResult<T>> {
  const controller = new AbortController();
  let timer: ReturnType<typeof setTimeout> | undefined;
  const timedOut = new Promise<GitFailure>((resolve) => {
    timer = setTimeout(() => {
      controller.abort();
      resolve({ ok: false, busy: false });
    }, GIT_REQUEST_TIMEOUT_MS);
  });
  try {
    return await Promise.race([read<T>(proxy, path, controller.signal), timedOut]);
  } finally {
    clearTimeout(timer);
  }
}

/** 排進這個分頁的佇列；同一個網址還沒開始就共用。出錯（斷線、逾時）回 `ok: false` 並記下。 */
function getGit<T>(path: string): Promise<GitResult<T>> {
  const proxy = getActiveProxyUrl();
  const key = `${proxy} ${path}`;
  const shared = waiting.get(key);
  if (shared) return shared as Promise<GitResult<T>>;
  const before = queues.get(proxy) ?? Promise.resolve();
  const run = before
    .then(() => {
      waiting.delete(key);
      return readGit<T>(proxy, path);
    })
    .catch((error: unknown): GitFailure => {
      logSSOTError(error, "useProjectGit");
      return { ok: false, busy: false };
    });
  waiting.set(key, run);
  queues.set(proxy, run);
  void run.then(() => {
    if (queues.get(proxy) === run) queues.delete(proxy);
  });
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

/** 頂列讀不了（不是忙碌）時的結果：沒有分支，`state` 不是 ok，顯示問號。 */
const UNREADABLE_HEAD: GitHeadView = {
  state: "unreadable", reason: null, branch: null, detached: null, head: null, worktrees: [], push_to_main: false,
};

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
 * 頂列：分支與 HEAD；`busy` 時保留這個專案上一次的結果（還沒有時、以及其他讀不了〔權限、斷線、
 * 逾時〕時是 `state: "unreadable"`，頂列顯示問號）。只記最後一個專案的結果；沒有專案、或還沒讀到這個專案時是 null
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
      else setFound((prev) => (result.busy && prev?.projectId === projectId ? prev : { projectId, head: UNREADABLE_HEAD }));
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
