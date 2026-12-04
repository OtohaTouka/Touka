"use client";
/**
 * 對話上方的「專案名・分支」（ADR-0341 PR 2）：桌面在 `MainAreaControls` 的插槽，手機在頂列。
 * 這段對話沒綁專案時不顯示；repo 另外開了 worktree 時多一個小標記（滑過去看名稱與分支）；
 * repo 設定會讓不帶參數的 push 推到 main 時多一個提醒。換對話、回合結束時重讀。
 */
import { useTranslation } from "react-i18next";
import { AlertTriangle, FolderGit2, Layers } from "lucide-react";
import { useProjectGitHead, useTurnEndKey } from "@/hooks/useProjectGit";
import { shownGitText } from "@/lib/git_display";
import { useChat } from "@/lib/providers/ChatProvider";
import { useProjects } from "@/lib/providers/ProjectProvider";
import { useSessionList } from "@/lib/providers/SessionListProvider";
import type { GitHeadView } from "@/lib/types";

const SHORT_COMMIT = 7;

function branchText(head: GitHeadView | null): string | null {
  if (!head || head.state !== "ok") return null;
  if (head.branch) return shownGitText(head.branch);
  return head.detached ? head.detached.slice(0, SHORT_COMMIT) : null;
}

export function ProjectBranchChip() {
  const { t } = useTranslation();
  const { activeSessionId } = useChat();
  const { sessions } = useSessionList();
  const { projects } = useProjects();
  const projectId = sessions.find((s) => s.id === activeSessionId)?.project_id ?? null;
  const head = useProjectGitHead(projectId, useTurnEndKey());
  if (!projectId) return null;

  const project = shownGitText(projects.find((p) => p.id === projectId)?.name ?? projectId);
  const branch = branchText(head);
  const worktrees = head?.state === "ok" ? head.worktrees ?? [] : [];
  const label = branch ? t("git.chip_label", { project, branch }) : t("git.chip_label_no_branch", { project });

  return (
    <div className="flex items-center gap-1.5 min-w-0 px-2 text-xs text-muted-foreground" title={label} aria-label={label} role="status">
      <FolderGit2 className="w-3.5 h-3.5 shrink-0" aria-hidden="true" />
      <span className="truncate">
        {project}
        {branch && <span className="font-mono text-foreground">・{branch}</span>}
      </span>
      {worktrees.length > 0 && (
        <span
          className="flex items-center gap-0.5 shrink-0"
          title={worktrees
            .map((w) => (w.branch
              ? t("git.worktree_item", { name: shownGitText(w.name), branch: shownGitText(w.branch) })
              : t("git.worktree_detached", { name: shownGitText(w.name) })))
            .join("\n")}
          aria-label={t("git.worktrees", { count: worktrees.length })}
        >
          <Layers className="w-3 h-3" aria-hidden="true" />
          {worktrees.length}
        </span>
      )}
      {head?.state === "ok" && head.push_to_main && (
        <span className="shrink-0 text-destructive" title={t("git.push_to_main")} aria-label={t("git.push_to_main")}>
          <AlertTriangle className="w-3.5 h-3.5" aria-hidden="true" />
        </span>
      )}
    </div>
  );
}
