"use client";

import React from "react";
import { useTranslation } from "react-i18next";
import { ImageOff, Loader2 } from "lucide-react";
import { isVector, useSignedPicture, type PictureProblem } from "@/hooks/useSignedPicture";
import { pictureName, projectPictureApi, type ProjectPicturesValue } from "@/lib/projectPictures";
import { shownGitName } from "@/lib/git_display";
import { cn } from "@/lib/utils";

/**
 * 縮圖最高多少像素。還不知道長寬時先佔住 h-96（384），載入後只會變矮，不把下面的字推出畫面：
 * 所以要扣掉外框兩條線與「之後改過」那一行。
 */
const THUMBNAIL_HEIGHT = 384 - 2 - 16;
/** 檔案時間比回覆完成晚這麼多才算「之後改過」：寫完檔到回覆寫完之間總有一點落差。 */
const CHANGED_AFTER_MS = 5_000;

/** 這則訊息寫完的時間；還在寫時沒有。用 context 交進來：寫完那一刻圖片元件才不會換一個、閃一下。 */
export const WrittenAt = React.createContext<number | undefined>(undefined);

const WORTH_ANOTHER_TRY = ["unavailable", "missing", "broken", "stalled"];

/** 圖看不到時的說明，帶著靈魂寫的說明與路徑；只用 span，放得進段落。 */
export function PictureNote({ problem, alt, path, retry }: {
  problem: PictureProblem | "outside" | "not_here" | "no_project"; alt?: string; path?: string; retry?: () => void;
}) {
  const { t } = useTranslation();
  return (
    <span className="inline-flex max-w-full flex-wrap items-center gap-1 rounded border border-border px-2 py-0.5 text-xs text-muted-foreground not-prose">
      <ImageOff size={12} aria-hidden="true" />
      <span>{t(`pictures.problem.${problem}`)}</span>
      {alt && <span>{alt}</span>}
      {path && <span className="break-all font-mono">{shownGitName(path)}</span>}
      {retry && WORTH_ANOTHER_TRY.includes(problem) && (
        <button type="button" onClick={retry} className="underline hover:text-primary">{t("pictures.retry")}</button>
      )}
    </span>
  );
}

interface ProjectPictureProps { path: string; alt?: string; project: ProjectPicturesValue }

/** 回覆裡的專案圖片（ADR-0392）：捲到才抓，點了叫整頁那一個放大畫面開。 */
export function ProjectPicture({ path, alt, project }: ProjectPictureProps) {
  const { t } = useTranslation();
  const writtenAt = React.useContext(WrittenAt);
  const [box, setBox] = React.useState<HTMLElement | null>(null);
  const [seen, setSeen] = React.useState(() => typeof IntersectionObserver === "undefined");
  React.useEffect(() => {
    if (seen || !box) return;
    const watcher = new IntersectionObserver((entries) => {
      if (entries.some((entry) => entry.isIntersecting)) setSeen(true);
    });
    watcher.observe(box);
    return () => watcher.disconnect();
  }, [seen, box]);
  const { picture, paintMark, retry, loaded, broken } = useSignedPicture(projectPictureApi(project.projectId, path), { enabled: seen });

  const { size, modifiedAt, problem } = picture ?? {};
  // 向量圖放大不會糊；只寫比例、沒寫大小的，瀏覽器說它只有 150 高
  const scale = size && Math.min(isVector(picture?.url) ? Infinity : 1, THUMBNAIL_HEIGHT / size.height);
  const changed = modifiedAt !== undefined && writtenAt !== undefined && modifiedAt > writtenAt + CHANGED_AFTER_MS;
  const open = (event: React.MouseEvent) => {
    event.preventDefault(); // 圖在連結裡時，點圖是放大
    event.stopPropagation();
    project.openPicture(path);
  };
  return (
    <span ref={setBox} className={cn("inline-block max-w-full align-top not-prose", !size && !problem && "h-96")}>
      {problem ? <PictureNote problem={problem} alt={alt} path={path} retry={retry} /> : picture?.url ? (
        <button type="button" onClick={open} title={t("pictures.enlarge")}
          className="block max-w-full cursor-zoom-in overflow-hidden rounded-lg border border-border bg-white bg-clip-padding">
          <img
            {...paintMark} src={picture.url} alt={alt || pictureName(path)} decoding="async"
            width={size && scale && Math.round(size.width * scale)} height={size && scale && Math.round(size.height * scale)}
            className="block h-auto max-h-96 max-w-full object-contain"
            onLoad={(event) => loaded(event.currentTarget)} onError={broken}
          />
        </button>
      ) : (
        <span className="flex h-full w-96 max-w-full items-center justify-center gap-2 rounded-lg border border-border text-xs text-muted-foreground">
          <Loader2 size={14} className="animate-spin" aria-hidden="true" />
          {t("pictures.loading")}
        </span>
      )}
      {changed && <span className="block text-xs text-muted-foreground">{t("pictures.changed_since")}</span>}
    </span>
  );
}
