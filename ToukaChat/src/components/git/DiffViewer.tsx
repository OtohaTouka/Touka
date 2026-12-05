"use client";
/**
 * 一個檔的 diff 對話框（ADR-0341 PR 2；回合卡片 PR 3 也用）。
 *
 * 檔名與每一行一律當純文字顯示、不可印的字寫成跳脫碼（`shownGitName`、`shownDiffLine`；diff 的行
 * 留 tab，CRLF 檔行尾的 CR 不顯示）。每一行裁掉超出的部分（大量組合字元疊不到別行）。隱藏的檔（`.env` 類、
 * 私鑰、Touka 的密碼檔名）、二進位、太大的檔只說原因，不顯示內容。
 */
import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { Loader2 } from "lucide-react";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/dialog";
import { fetchGitDiff, type GitResult } from "@/hooks/useProjectGit";
import { errorMsg } from "@/lib/error_handler";
import { gitStateKey, shownDiffLine, shownGitName } from "@/lib/git_display";
import type { GitDiffView } from "@/lib/types";
import { cn } from "@/lib/utils";

interface DiffViewerProps {
  projectId: string;
  /** repo 裡的路徑（原樣，不跳脫）；null 時對話框關著。 */
  path: string | null;
  onClose: () => void;
  /** 和哪個 commit 比；沒給是上次 commit（HEAD）。 */
  base?: string;
  /** 之前看到的內容編號：現在不同就提示「之後又改過」。 */
  expect?: string | null;
}

function lineClass(line: string): string {
  if (line.startsWith("@@")) return "text-muted-foreground bg-muted/40";
  if (line.startsWith("+")) return "text-primary bg-primary/10";
  if (line.startsWith("-")) return "text-destructive bg-destructive/10";
  return "text-foreground/80";
}

function failureText(result: Extract<GitResult<GitDiffView>, { ok: false }>, t: (key: string) => string): string {
  if (result.busy) return errorMsg("PROJECT_GIT_BUSY");
  if (result.code === "PROJECT_GIT_UNSUPPORTED") return t(gitStateKey(result.state ?? "", result.reason));
  if (result.code === "VALIDATION_ERROR") return t("git.diff.not_available");
  return t("git.diff.failed");
}

function DiffNotice({ diff }: { diff: GitDiffView }) {
  const { t } = useTranslation();
  const notes: string[] = [];
  if (diff.changed_since) notes.push(t("git.diff.changed_since"));
  if (diff.hidden) notes.push(t("git.diff.hidden"));
  else if (diff.binary) notes.push(t("git.diff.binary"));
  else if (diff.too_large) notes.push(t("git.diff.too_large"));
  if (diff.truncated) notes.push(t("git.diff.truncated"));
  if ((diff.lines ?? []).some((line) => line.endsWith("\r"))) notes.push(t("git.diff.crlf"));
  if (notes.length === 0) return null;
  return (
    <ul className="flex flex-col gap-1 text-xs text-muted-foreground">
      {notes.map((note) => <li key={note}>{note}</li>)}
    </ul>
  );
}

function DiffBody({ diff }: { diff: GitDiffView }) {
  const { t } = useTranslation();
  const counted = diff.additions != null && diff.deletions != null;
  const lines = diff.lines ?? [];
  return (
    <div className="flex flex-col gap-3 shrink-0">
      <div className="flex items-center gap-3 text-xs">
        <span className="font-semibold text-foreground">{t(`git.change.${diff.status}`, { defaultValue: diff.status })}</span>
        {counted && (
          <span className="font-mono">
            <span className="text-primary">+{diff.additions}</span>{" "}
            <span className="text-destructive">−{diff.deletions}</span>
          </span>
        )}
      </div>
      <DiffNotice diff={diff} />
      {lines.length > 0 && (
        <pre className="text-xs font-mono overflow-auto custom-scrollbar max-h-96 rounded-lg border border-border bg-background">
          {/* 每一行和最長那行一樣寬：長行不被裁掉、可以橫向捲到行尾（底色也到行尾）；
              上下照樣裁（疊在一起的組合字元不會蓋到別行） */}
          <div className="inline-block min-w-full">
            {lines.map((line, index) => (
              <div key={index} className={cn("px-2 whitespace-pre overflow-y-clip", lineClass(line))}>
                {shownDiffLine(line) || " "}
              </div>
            ))}
          </div>
        </pre>
      )}
    </div>
  );
}

export function DiffViewer({ projectId, path, onClose, base, expect }: DiffViewerProps) {
  const { t } = useTranslation();
  const [result, setResult] = useState<GitResult<GitDiffView> | null>(null);

  useEffect(() => {
    let live = true;
    // eslint-disable-next-line react-hooks/set-state-in-effect -- 換檔時先清掉上一個檔的結果
    setResult(null);
    if (path === null) return;
    fetchGitDiff(projectId, path, { base, expect }).then((found) => {
      if (live) setResult(found);
    });
    return () => {
      live = false;
    };
  }, [projectId, path, base, expect]);

  return (
    <Dialog open={path !== null} onOpenChange={(open) => { if (!open) onClose(); }}>
      <DialogContent
        overlayClassName="bg-black/60 backdrop-blur-sm"
        className="bg-card border border-border rounded-2xl shadow-2xl w-11/12 max-w-4xl max-h-[85vh] overflow-y-auto p-5 flex flex-col gap-3"
      >
        <DialogTitle className="text-sm font-semibold text-foreground font-mono break-all overflow-hidden shrink-0">
          {shownGitName(path ?? "")}
        </DialogTitle>
        <DialogDescription className="text-xs text-muted-foreground">
          {t(base ? "git.diff.against_commit" : "git.diff.against_head", { commit: (base ?? "").slice(0, 7) })}
        </DialogDescription>
        {result === null ? (
          <div className="flex items-center gap-2 text-xs text-muted-foreground">
            <Loader2 className="w-4 h-4 animate-spin" aria-hidden="true" />
            {t("git.loading")}
          </div>
        ) : result.ok ? (
          <DiffBody diff={result.data} />
        ) : (
          <p role="alert" className="text-xs text-destructive">{failureText(result, t)}</p>
        )}
      </DialogContent>
    </Dialog>
  );
}
