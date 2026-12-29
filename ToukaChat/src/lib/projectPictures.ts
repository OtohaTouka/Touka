/** 專案裡的圖（ADR-0386）：目前對話的專案與「開放大畫面」。`ProjectPicturesScope` 給值，沒有專案時是 null。 */
import { createContext, useContext } from "react";

export interface ProjectPicturesValue {
  projectId: string;
  onComputer: boolean;
  /** 路徑相對於專案資料夾。 */
  openPicture: (path: string) => void;
}

export const ProjectPictures = createContext<ProjectPicturesValue | null>(null);
export const useProjectPictures = () => useContext(ProjectPictures);

export function projectPictureApi(projectId: string, path: string): string {
  return `/v1/ui/projects/${encodeURIComponent(projectId)}/image?${new URLSearchParams({ path })}`;
}

/** 哪些檔名當成圖片；看不看得懂由後端看內容決定。 */
export const PICTURE_SUFFIX = String.raw`\.(?:png|jpe?g|webp|gif|svg)`;
const PICTURE_NAME = new RegExp(`${PICTURE_SUFFIX}$`, "i");
export const isShownPicture = (name: string) => PICTURE_NAME.test(name);

export const pictureName = (path: string) => path.slice(path.lastIndexOf("/") + 1);
