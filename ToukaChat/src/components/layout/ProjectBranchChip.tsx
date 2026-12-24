"use client";
/**
 * 對話上方的「專案名・分支」（ADR-0341 PR 2）：桌面在 `MainAreaControls` 的插槽，手機在頂列。
 * 這段對話沒綁專案時不顯示；repo 另外開了 worktree 時多一個小標記（滑過去看名稱與分支）；
 * repo 設定讓不帶參數的 push 可能推到 main 時多一個提醒（也寫進報讀器讀的標籤）；讀不了時多一個問號
 * （看不出不帶參數的 push 會推到哪裡，也寫進標籤）。換專案、這段對話一回合結束時重讀（換到同一個專案的另一段對話不重讀）。
 */
import { useTranslation } from "react-i18next";
import { AlertTriangle, CircleHelp, FolderGit2, Layers } from "lucide-react";
import { useProjectGitHead, useTurnEndKey } from "@/hooks/useProjectGit";
import { gitPushUnknown, shownGitName } from "@/lib/git_display";
import { useChat } from "@/lib/providers/ChatProvider";
import { useProjects } from "@/lib/providers/ProjectProvider";
import { useSessionList } from "@/lib/providers/SessionListProvider";
import type { GitHeadView } from "@/lib/types";

const SHORT_COMMIT = 7;

function branchText(head: GitHeadView | null): string | null {
  if (!head || head.state !== "ok") return null;
  if (head.branch) return shownGitName(head.branch);
  return head.detached ? head.detached.slice(0, SHORT_COMMIT) : null;
}

export function ProjectBranchChip() {
  const { t } = useTranslation();
  const { activeSessionId } = useChat();
  const { sessions } = useSessionList();
  const { projects } = useProjects();
  const projectId = sessions.find((s) => s.id === activeSessionId)?.project_id ?? null;
  const listed = projects.find((p) => p.id === projectId);
  // 資料夾在電腦上的，Touka 讀不到 git（ADR-0378）
  const onComputer = listed?.on_computer === true;
  const saysComputer = onComputer && listed.owned_by !== 'nobody'; // 沒有主人的，不知道在哪裡
  const head = useProjectGitHead(onComputer ? null : projectId, useTurnEndKey());
  if (!projectId) return null;

  const project = shownGitName(listed?.name ?? projectId);
  const branch = branchText(head);
  const worktrees = head?.state === "ok" ? head.worktrees ?? [] : [];
  const pushToMain = head?.state === "ok" && head.push_to_main === true;
  const pushUnknown = head ? gitPushUnknown(head.state) : false;
  const label = [
    branch ? t("git.chip_label", { project, branch }) : t("git.chip_label_no_branch", { project }),
    ...(worktrees.length > 0 ? [t("git.worktrees", { count: worktrees.length })] : []),
    ...(pushToMain ? [t("git.push_to_main")] : []),
    ...(pushUnknown ? [t("git.push_unknown")] : []),
    ...(saysComputer ? [t("git.on_computer")] : []),
  ].join(t("git.label_separator"));

  return (
    <div className="flex items-center gap-1.5 min-w-0 px-2 text-xs text-muted-foreground" title={label} aria-label={label} role="status">
      <FolderGit2 className="w-3.5 h-3.5 shrink-0" aria-hidden="true" />
      <span className="truncate">
        {project}
        {branch && <span className="font-mono text-foreground">・{branch}</span>}
        {saysComputer && <span>・{t("git.on_computer")}</span>}
      </span>
      {worktrees.length > 0 && (
        <span
          className="flex items-center gap-0.5 shrink-0"
          title={worktrees
            .map((w) => (w.branch
              ? t("git.worktree_item", { name: shownGitName(w.name), branch: shownGitName(w.branch) })
              : t("git.worktree_detached", { name: shownGitName(w.name) })))
            .join("\n")}
          aria-hidden="true"
        >
          <Layers className="w-3 h-3" aria-hidden="true" />
          {worktrees.length}
        </span>
      )}
      {pushToMain && (
        <span className="shrink-0 text-destructive" title={t("git.push_to_main")} aria-hidden="true">
          <AlertTriangle className="w-3.5 h-3.5" aria-hidden="true" />
        </span>
      )}
      {pushUnknown && (
        <span className="shrink-0" title={t("git.push_unknown")} aria-hidden="true">
          <CircleHelp className="w-3.5 h-3.5" aria-hidden="true" />
        </span>
      )}
    </div>
  );
}
