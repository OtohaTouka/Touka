"use client";
/**
 * 專案側欄的 git 區塊（ADR-0341 PR 2）：目前分支、最近 5 個 commit、已暫存／已修改／新檔，點檔名看
 * diff（和上次 commit 比）。換專案、這段對話一回合結束、按重新整理時才讀；不輪詢。
 */
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { AlertTriangle, GitBranch, RefreshCw } from "lucide-react";
import { Button } from "@/components/ui/button";
import { DiffViewer } from "@/components/git/DiffViewer";
import { useProjectGitStatus, useTurnEndKey } from "@/hooks/useProjectGit";
import { errorMsg } from "@/lib/error_handler";
import {
  gitFileGroups, gitPushUnknown, gitStateKey, shownGitName, shownGitText, type GitFileGroup,
} from "@/lib/git_display";
import type { GitFileView, GitStatusView } from "@/lib/types";
import { formatToTaipeiDate } from "@/lib/time_utils";
import { cn } from "@/lib/utils";

const GROUPS: GitFileGroup[] = ["conflicts", "staged", "unstaged", "untracked"];
const SECONDS_TO_MS = 1000;

function Notes({ status }: { status: GitStatusView }) {
  const { t } = useTranslation();
  const notes: string[] = [];
  if (status.approximate) notes.push(t("git.approximate"));
  if (status.untracked_listed === false) notes.push(t("git.untracked_not_listed"));
  if (status.truncated) notes.push(t("git.truncated", { count: status.files?.length ?? 0 }));
  if (notes.length === 0) return null;
  return (
    <ul className="flex flex-col gap-1 text-xs text-muted-foreground">
      {notes.map((note) => <li key={note}>{note}</li>)}
    </ul>
  );
}

function BranchLine({ status }: { status: GitStatusView }) {
  const { t } = useTranslation();
  const worktrees = status.worktrees ?? [];
  return (
    <div className="flex flex-col gap-1 text-xs">
      <span className="font-mono text-foreground truncate">
        {status.branch
          ? t("git.branch", { branch: shownGitName(status.branch) })
          : t("git.detached", { commit: (status.detached ?? "").slice(0, 7) })}
      </span>
      {worktrees.length > 0 && (
        <div className="flex flex-col gap-0.5 text-muted-foreground">
          <span>{t("git.worktrees", { count: worktrees.length })}</span>
          <ul className="flex flex-col gap-0.5 pl-2 font-mono">
            {worktrees.map((w) => (
              <li key={w.name} className="truncate">
                {w.branch
                  ? t("git.worktree_item", { name: shownGitName(w.name), branch: shownGitName(w.branch) })
                  : t("git.worktree_detached", { name: shownGitName(w.name) })}
              </li>
            ))}
          </ul>
        </div>
      )}
      {status.push_to_main && (
        <span role="note" className="flex items-start gap-1 text-destructive">
          <AlertTriangle className="w-3 h-3 mt-0.5 shrink-0" aria-hidden="true" />
          {t("git.push_to_main")}
        </span>
      )}
    </div>
  );
}

function RecentCommits({ status }: { status: GitStatusView }) {
  const { t } = useTranslation();
  const commits = status.recent_commits ?? [];
  if (commits.length === 0) return <p className="text-xs text-muted-foreground italic">{t("git.no_commits")}</p>;
  return (
    <div className="flex flex-col gap-1">
      <span className="text-xs font-semibold text-muted-foreground">{t("git.recent_commits")}</span>
      <ul className="flex flex-col gap-1">
        {commits.map((commit) => (
          <li key={commit.id} className="flex items-baseline gap-2 text-xs min-w-0">
            <span className="font-mono text-primary shrink-0">{commit.short}</span>
            <span className="truncate text-foreground/80" title={shownGitText(commit.subject)}>{shownGitText(commit.subject)}</span>
            {commit.time != null && (
              <span className="text-muted-foreground shrink-0">{formatToTaipeiDate(commit.time * SECONDS_TO_MS)}</span>
            )}
          </li>
        ))}
      </ul>
    </div>
  );
}

function FileGroup({ group, files, onOpen }: { group: GitFileGroup; files: GitFileView[]; onOpen: (path: string) => void }) {
  const { t } = useTranslation();
  if (files.length === 0) return null;
  return (
    <div className="flex flex-col gap-0.5">
      <span className={cn("text-xs font-semibold", group === "conflicts" ? "text-destructive" : "text-muted-foreground")}>
        {t(`git.group.${group}`)} ({files.length})
      </span>
      {files.map((file) => {
        const shown = shownGitName(file.path);
        const folder = file.path.endsWith("/");
        return folder ? (
          <span key={file.path} className="px-1.5 py-0.5 text-xs font-mono text-foreground/70 truncate">{shown}</span>
        ) : (
          <button
            key={file.path}
            type="button"
            onClick={() => onOpen(file.path)}
            aria-label={t("git.open_diff", { path: shown })}
            title={shown}
            className="px-1.5 py-0.5 rounded-md text-left text-xs font-mono text-foreground/80 truncate hover:bg-muted focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/40"
          >
            {shown}
          </button>
        );
      })}
    </div>
  );
}

function Changes({ status, onOpen }: { status: GitStatusView; onOpen: (path: string) => void }) {
  const { t } = useTranslation();
  const files = status.files ?? [];
  if (files.length === 0) return <p className="text-xs text-muted-foreground italic">{t("git.no_changes")}</p>;
  const grouped = Object.fromEntries(GROUPS.map((g) => [g, [] as GitFileView[]])) as Record<GitFileGroup, GitFileView[]>;
  for (const file of files) for (const group of gitFileGroups(file.staged, file.worktree)) grouped[group].push(file);
  return (
    <div className="flex flex-col gap-2 max-h-80 overflow-y-auto custom-scrollbar">
      {GROUPS.map((group) => <FileGroup key={group} group={group} files={grouped[group]} onOpen={onOpen} />)}
    </div>
  );
}

export default function GitPanel({ projectId }: { projectId: string }) {
  const { t } = useTranslation();
  const turnEnd = useTurnEndKey();
  const { status, loading, busy, failed, refresh } = useProjectGitStatus(projectId, turnEnd);
  const [openPath, setOpenPath] = useState<string | null>(null);

  return (
    <section className="flex flex-col gap-2" aria-label={t("git.heading")}>
      <div className="flex items-center justify-between">
        <div className="flex items-center gap-2">
          <GitBranch className="w-4 h-4 text-primary" aria-hidden="true" />
          <span className="text-xs font-black uppercase tracking-widest text-muted-foreground">{t("git.heading")}</span>
        </div>
        <Button
          variant="ghost"
          size="icon"
          aria-label={t("git.refresh")}
          className="h-7 w-7 rounded-lg"
          onClick={refresh}
          disabled={loading}
        >
          <RefreshCw className={cn("w-3.5 h-3.5", loading && "animate-spin")} />
        </Button>
      </div>
      <div className="flex flex-col gap-3 bg-background rounded-xl border border-border p-3">
        {busy && <p role="status" className="text-xs text-muted-foreground">{errorMsg("PROJECT_GIT_BUSY")}</p>}
        {failed && !status && <p role="alert" className="text-xs text-destructive">{t("git.failed")}</p>}
        {!status ? (
          !busy && !failed && <p className="text-xs text-muted-foreground">{t("git.loading")}</p>
        ) : status.state !== "ok" ? (
          <>
            <p className="text-xs text-muted-foreground">{t(gitStateKey(status.state, status.reason))}</p>
            {gitPushUnknown(status.state) && (
              <p className="text-xs text-muted-foreground">{t("git.push_unknown")}</p>
            )}
          </>
        ) : (
          <>
            <BranchLine status={status} />
            <Notes status={status} />
            <RecentCommits status={status} />
            <span className="text-xs font-semibold text-muted-foreground">{t("git.changes")}</span>
            <Changes status={status} onOpen={setOpenPath} />
          </>
        )}
        {status && status.state !== "no_git" && (
          <p className="text-xs text-muted-foreground">{t("git.run_warning")}</p>
        )}
      </div>
      <DiffViewer projectId={projectId} path={openPath} onClose={() => setOpenPath(null)} />
    </section>
  );
}
