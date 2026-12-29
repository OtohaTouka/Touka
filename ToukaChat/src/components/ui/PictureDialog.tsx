"use client";

import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Button } from "@/components/ui/button";
import { Dialog, DialogClose, DialogContent, DialogTitle } from "@/components/ui/dialog";
import { PictureNote } from "@/components/markdown/ProjectPicture";
import { useSignedPicture } from "@/hooks/useSignedPicture";
import { saveBlob } from "@/lib/export-utils";
import { shownGitName } from "@/lib/git_display";
import { cn } from "@/lib/utils";

/** 放大看一張要登入才拿得到的圖（ADR-0392）；打開時再問一次有沒有換過。給 API 路徑就能用，不限專案的圖。 */
export function PictureDialog({ path, name, onClose }: { path: string; name: string; onClose: () => void }) {
  const { t } = useTranslation();
  const [opener] = useState(() => document.activeElement); // 不是 DialogTrigger 開的，關掉後焦點要自己還
  const [actualSize, setActualSize] = useState(false);
  const { picture, paintMark, retry, loaded, broken } = useSignedPicture(path, { enabled: true, recheck: true });
  const url = picture?.url;
  const save = () => {
    if (!url) return;
    const text = atob(url.slice(url.indexOf(",") + 1));
    const bytes = new Uint8Array(text.length);
    for (let i = 0; i < text.length; i += 1) bytes[i] = text.charCodeAt(i); // Uint8Array.from 慢二十倍，20 MB 會頓一下
    saveBlob(new Blob([bytes], { type: "application/octet-stream" }), name);
  };
  return (
    <Dialog open onOpenChange={(open) => { if (!open) onClose(); }}>
      <DialogContent
        aria-describedby={undefined}
        onCloseAutoFocus={(event) => { event.preventDefault(); if (opener instanceof HTMLElement) opener.focus(); }}
        overlayClassName="bg-black/60 backdrop-blur-sm"
        className="flex max-h-[95vh] w-11/12 max-w-6xl flex-col gap-3 rounded-2xl border border-border bg-card p-4 shadow-2xl"
      >
        <DialogTitle className="shrink-0 break-all font-mono text-sm font-semibold text-foreground">{shownGitName(name)}</DialogTitle>
        {url ? (
          <div className="min-h-0 overflow-auto rounded-lg bg-white">
            <img
              {...paintMark} src={url} alt={name} onLoad={(event) => loaded(event.currentTarget)} onError={broken}
              className={cn("mx-auto block", actualSize ? "max-w-none" : "max-h-[75vh] max-w-full object-contain")}
            />
          </div>
        ) : picture?.problem ? (
          <PictureNote problem={picture.problem} retry={retry} />
        ) : (
          <p role="status" className="text-xs text-muted-foreground">{t("pictures.loading")}</p>
        )}
        <div className="flex shrink-0 flex-wrap justify-end gap-2">
          {url && (
            <>
              <Button size="sm" variant="outline" onClick={() => setActualSize((now) => !now)}>
                {t(actualSize ? "pictures.fit" : "pictures.actual_size")}
              </Button>
              <Button size="sm" variant="outline" onClick={save}>{t("pictures.save")}</Button>
            </>
          )}
          <DialogClose asChild><Button size="sm">{t("pictures.close")}</Button></DialogClose>
        </div>
      </DialogContent>
    </Dialog>
  );
}
