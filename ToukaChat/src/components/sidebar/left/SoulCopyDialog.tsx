import { useId, useRef } from "react";
import { useTranslation } from "react-i18next";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/dialog";
import type { SoulCopyRequest } from "@/hooks/useSessionActions";
import type { SoulCopyView } from "@/lib/types";

interface SoulCopyDialogProps {
  request: SoulCopyRequest | null;
  onAnswer: (soulToo: boolean) => void;
  onCancel: () => void;
  /** 不是從 Trigger 打開的，關掉時由呼叫端把焦點放回去。 */
  returnFocus: () => void;
}

/** 刪除對話，而靈魂那裡另外留了一份：讓他選只刪這邊的，還是兩邊都刪。 */
export function SoulCopyDialog({ request, onAnswer, onCancel, returnFocus }: SoulCopyDialogProps) {
  const { t } = useTranslation();
  const cancelButton = useRef<HTMLButtonElement>(null);
  const afterId = useId();
  const view: Partial<SoulCopyView> = request?.view ?? {};
  const { kind, may_delete: mayDelete } = view;
  const extras = (["merged", "others_wrote", "import_file"] as const).filter(key => mayDelete && view[key]);
  const busy = request?.state === "busy"; // 用 aria-disabled：焦點留在按下的那個，沒刪成可以直接再按
  const off = { "aria-disabled": busy, className: "aria-disabled:cursor-default aria-disabled:opacity-50 h-10 rounded-xl" };
  const only = kind === "left_behind" ? "off_list" : mayDelete || kind === "unknown" ? "only_mine" : "only_talk";
  const lines = [
    kind !== "left_behind" && t("sidebar.soul_copy.gone"),
    kind === "home" && t("sidebar.soul_copy.home"),
    kind === "split" && t("sidebar.soul_copy.split", { count: view.messages }),
    ...extras.map(key => t(`sidebar.soul_copy.${key}`)),
    t(`sidebar.soul_copy.${mayDelete ? "last_chance" : kind === "unknown" || kind === "left_behind" ? kind : "not_owner"}`),
  ].filter(Boolean);
  return (
    <Dialog open={request !== null} onOpenChange={(open) => { if (!open) onCancel(); }}>
      <DialogContent
        overlayClassName="bg-background/60 backdrop-blur-md"
        onOpenAutoFocus={(e) => { e.preventDefault(); cancelButton.current?.focus(); }}
        onCloseAutoFocus={(e) => { e.preventDefault(); returnFocus(); }}
        className="bg-card border-border flex max-h-full w-11/12 max-w-md flex-col gap-4 overflow-y-auto rounded-3xl border p-6 shadow-2xl"
      >
        <DialogTitle className="text-foreground break-words text-lg font-black">
          {t("sidebar.soul_copy.title", { title: request?.title })}
        </DialogTitle>
        <DialogDescription asChild>
          <div className="text-foreground/80 space-y-2 text-sm leading-relaxed">
            {lines.map(line => <p key={line as string}>{line}</p>)}
          </div>
        </DialogDescription>
        {request?.state && !busy && <p role="alert" className="text-status-error text-sm font-bold">{t(`sidebar.soul_copy.${request.state}`)}</p>}
        <div className="flex flex-col gap-2">
          <Button variant="outline" onClick={() => onAnswer(false)} {...off}>
            {t(`sidebar.soul_copy.${only}`)}
          </Button>
          {mayDelete && (
            <Button variant="destructive" aria-describedby={afterId} onClick={() => onAnswer(true)} {...off}>
              {t("sidebar.soul_copy.both")}
            </Button>
          )}
          <Button ref={cancelButton} variant="secondary" onClick={onCancel} {...off}>
            {t("sidebar.soul_copy.cancel")}
          </Button>
        </div>
        <p role="status" className="text-muted-foreground text-xs empty:sr-only">{busy && t("sidebar.soul_copy.deleting")}</p>
        {mayDelete && <p id={afterId} className="text-muted-foreground text-xs leading-relaxed">{t("sidebar.soul_copy.after")}</p>}
      </DialogContent>
    </Dialog>
  );
}
