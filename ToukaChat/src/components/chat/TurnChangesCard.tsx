"use client";

import { useState } from "react";
import { useTranslation } from "react-i18next";
import { FileDiff } from "lucide-react";
import { DiffViewer } from "@/components/git/DiffViewer";
import { MAX_TURN_COMMITS, parseTurnFiles, type TurnFile, type TurnFiles } from "@/lib/chat/turnFiles";
import { shownGitName } from "@/lib/git_display";

interface TurnChangesCardProps {
  /** 存下的或串流來的 changedFiles：形狀不對就不畫。 */
  changed: unknown;
}

function notesOf(card: TurnFiles, t: (key: string, options?: Record<string, unknown>) => string): string[] {
  const notes: string[] = [];
  if (card.state !== "ok") return [t(`git.turn.state.${card.state}`)];
  if (card.commits === null) notes.push(t("git.turn.commits_unknown"));
  else if (card.commits >= MAX_TURN_COMMITS) notes.push(t("git.turn.commits_max", { count: card.commits }));
  else if (card.commits > 0) notes.push(t("git.turn.commits", { count: card.commits }));
  if (card.config_changed) notes.push(t("git.turn.config_changed"));
  if (card.truncated) notes.push(t("git.turn.truncated", { count: card.files.length }));
  if (card.unlisted > 0) notes.push(t("git.turn.unlisted", { count: card.unlisted }));
  if (card.approximate) notes.push(t("git.approximate"));
  return notes;
}

function FileRow({ file, onOpen }: { file: TurnFile; onOpen: (file: TurnFile) => void }) {
  const { t } = useTranslation();
  const repo = file.path.endsWith("/");
  const shown = shownGitName(file.path);
  const change = repo ? t("git.turn.repo") : t(`git.change.${file.change}`);
  const lines = file.additions === null || file.deletions === null ? null : `+${file.additions} −${file.deletions}`;
  const label = (
    <>
      <span className="shrink-0 text-muted-foreground">{change}</span>
      <span className="font-mono truncate">{shown}</span>
      {lines && <span className="shrink-0 font-mono text-muted-foreground">{lines}</span>}
    </>
  );
  if (repo || file.change === "unreadable") {
    return <li className="flex items-baseline gap-2 min-w-0 px-1.5 py-0.5 text-foreground/70">{label}</li>;
  }
  return (
    <li>
      <button
        type="button"
        onClick={() => onOpen(file)}
        aria-label={t("git.open_diff", { path: shown })}
        className="flex w-full items-baseline gap-2 min-w-0 px-1.5 py-0.5 rounded-md text-left text-foreground/80 hover:bg-muted focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/40"
      >
        {label}
      </button>
    </li>
  );
}

/**
 * ADR-0341 PR 3：回覆下方的回合卡片（這一回合改了哪些檔）。點檔名看這一回合開始時的 commit 到現在的 diff；
 * 回合結束後檔案又改過時，diff 對話框會說（expect 是回合結束時的內容編號）。名稱照 git 畫面的規則跳脫。
 */
export function TurnChangesCard({ changed }: TurnChangesCardProps) {
  const { t } = useTranslation();
  const [open, setOpen] = useState<TurnFile | null>(null);
  const card = parseTurnFiles(changed);
  if (!card) return null;
  const notes = notesOf(card, t);
  return (
    <section
      aria-label={t("git.turn.label")}
      className="my-2 flex flex-col gap-1.5 rounded-md border border-border/60 bg-muted/30 px-3 py-2 text-xs"
    >
      <span className="flex items-center gap-1.5 font-bold text-muted-foreground">
        <FileDiff className="w-3.5 h-3.5 shrink-0" aria-hidden="true" />
        {card.state === "ok" ? t("git.turn.summary", { count: card.files.length }) : t("git.turn.label")}
      </span>
      {notes.length > 0 && (
        <ul className="flex flex-col gap-0.5 text-muted-foreground">
          {notes.map((note) => <li key={note}>{note}</li>)}
        </ul>
      )}
      {card.files.length > 0 && (
        <ul className="flex flex-col gap-0.5 max-h-60 overflow-y-auto custom-scrollbar">
          {card.files.map((file) => <FileRow key={file.path} file={file} onOpen={setOpen} />)}
        </ul>
      )}
      {open && (
        <DiffViewer
          projectId={card.project}
          path={open.path}
          base={card.base ?? undefined}
          expect={open.hash}
          onClose={() => setOpen(null)}
        />
      )}
    </section>
  );
}
