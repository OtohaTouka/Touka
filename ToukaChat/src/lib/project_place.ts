import type { Project, ProjectFolder, ProjectPlaceView, ProjectPlaceWish } from "./types";

/** 一個專案最多選幾個電腦上的資料夾（後端 `MAX_PROJECT_FOLDERS`，測試對照 `openapi.json`）。 */
export const MAX_PROJECT_FOLDERS = 8;

type Where = ProjectPlaceView["where"];

/** 編輯專案時讀到的位置（ADR-0378）：是自己的、別人的、很早以前建沒有記主人的，或讀不到。 */
export type PlaceRead =
  | { kind: "mine"; place: ProjectPlaceView }
  | { kind: "theirs" | "nobodys" | "gone" | "failed" };

/** 人在表單裡改過的；沒碰過的沒有那一欄，重讀之後就跟著新的。 */
export interface PlaceEdit {
  to?: Where;
  root?: string;
  folders?: ProjectFolder[];
  main?: string | null;
}

export interface PlaceDraft extends Required<PlaceEdit> {
  /** 只問路徑、兩邊可以選、或不能改。 */
  ask: "path" | "both" | "nothing";
  /** 不是自己的：不能放到電腦上，存的時候也不說要放在哪裡。 */
  notMine: "theirs" | "nobodys" | null;
  /** 很早以前建的，沒有主人也沒有路徑：可以留空，只改名稱和說明。 */
  lost: boolean;
  /** 現在在哪裡；新專案是 null。 */
  from: Where | null;
}

export function placeDraft(
  project: Project | undefined, read: PlaceRead | null, edit: PlaceEdit, isAdmin: boolean,
): PlaceDraft {
  const now = read?.kind === "mine" ? read.place : null;
  const notMine = read?.kind === "theirs" || read?.kind === "nobodys" ? read.kind : null;
  const lost = notMine === "nobodys" && !project?.root_path.trim();
  const from = now?.where ?? (project ? "touka" : null);
  // 被降級的主人，已經在電腦上的還是收得回來
  const both = notMine ? isAdmin && !lost : isAdmin || from === "computer";
  return {
    ask: notMine === "theirs" && project?.on_computer ? "nothing" : both ? "both" : "path",
    notMine,
    lost,
    from,
    to: edit.to ?? from ?? "touka",
    root: edit.root ?? (now ? now.touka_root : project?.root_path) ?? "",
    folders: edit.folders ?? now?.folders ?? [],
    main: edit.main === undefined ? now?.main ?? null : edit.main,
  };
}

/** 勾或取消一個資料夾：只有從零個開始勾第一個時自動算主要的；拿掉主要的不自動換。 */
export function withFolder(draft: PlaceDraft, folder: ProjectFolder, chosen: boolean): PlaceEdit {
  const { folders, main } = draft;
  if (chosen) return { folders: [...folders, folder], main: folders.length ? main : folder.key };
  return { folders: folders.filter((one) => one.key !== folder.key), main: main === folder.key ? null : main };
}

/** 還缺什麼才能存；`folder` 是要新建的資料夾名稱（ADR-0397）。原本就在電腦上的可以全部拿掉。 */
export function placeMissing(name: string, draft: PlaceDraft, folder?: string): "name" | "root" | "folder" | "folders" | null {
  if (!name.trim()) return "name";
  if (draft.ask === "nothing") return null;
  if (draft.to === "touka" && folder !== undefined) return folder.trim() ? null : "folder";
  if (draft.to === "touka") return draft.root.trim() || draft.lost ? null : "root";
  return draft.folders.length || draft.from === "computer" ? null : "folders";
}

/** 改到電腦上之前怎麼留一份。專用空間在 Docker 裡，檔案總管看不到；資料夾不見了就沒有東西好複製。 */
function keepACopy(refused: { code: string; reason?: string | null } | null | undefined): string[] {
  if (!refused) return ["download_first"];
  if (refused.code === "SYSTEM_ERROR") return ["leaving_unknown"];
  if (refused.code === "PROJECT_FOLDER_MISSING") return ["cannot_download"];
  const outside = refused.reason === "not_dedicated_space" || refused.reason === "project_space_unavailable";
  return ["cannot_download", outside ? "copy_yourself" : "copy_from_docker"];
}

/** 存下去會怎樣，要先說的（`projects.place.notice` 底下的）。 */
export function placeNotices(project: Project | undefined, read: PlaceRead | null, draft: PlaceDraft): string[] {
  if (!project || draft.ask === "nothing" || draft.lost) return [];
  const now = read?.kind === "mine" ? read.place : null; // 清單可能是舊的，讀到的才算
  if (draft.from !== draft.to) {
    if (draft.to === "touka") return ["to_touka", "stops"];
    return ["to_computer", ...keepACopy(now?.leaving?.no_download), ...(now?.leaving?.avatar_of.length ? ["avatar"] : [])];
  }
  if (draft.to === "touka") return draft.root === (now ? now.touka_root : project.root_path) ? [] : ["moved"];
  const left = new Set(draft.folders.map((one) => one.key));
  if (!now || now.folders.every((one) => left.has(one.key))) return [];
  return left.size ? ["stops"] : ["none_left", "stops"];
}

/** 送給後端的位置：主人每次都帶 `place`；不是自己的不帶，帶了會被拒絕。 */
export function placeToSend(read: PlaceRead | null, draft: PlaceDraft): { root_path: string; place?: ProjectPlaceWish } {
  const inTouka = draft.ask !== "nothing" && draft.to === "touka";
  const root_path = inTouka ? draft.root : "";
  if (draft.notMine) return { root_path };
  const seen = read?.kind === "mine" ? read.place.seen : null;
  if (inTouka) return { root_path, place: { seen, to: "touka" } };
  return { root_path, place: { seen, to: "computer", folders: draft.folders.map((one) => one.key), main: draft.main } };
}
