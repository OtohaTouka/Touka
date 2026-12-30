import type { TFunction } from "i18next";
import type { ErrorCode } from "./error_codes";
import { errorMsg } from "./error_handler";
import type { NewFolderState } from "./types";

/** 存專案被拒絕時伺服器給的錯誤碼與原因（`detail.code`、`detail.reason`）。 */
export interface ProjectSaveFailure {
  code?: ErrorCode;
  reason?: string;
}

/** 專用空間（ADR-0332）的登記被拒絕的原因：每個都有自己的說明（下載被拒時也用）。 */
export const SPACE_REASONS: ReadonlySet<string> = new Set([
  "project_space_root",
  "project_not_top_level",
  "project_name_unsafe",
  "project_linked",
  "project_space_unavailable",
  "project_path_form",
]);

/** 清 HOME 前被擋下、等再久也不會自己好的原因（掃描、執行器設定）：說原因，不說「稍後再試」。 */
const HOME_REASONS: ReadonlySet<string> = new Set([
  "protected_location",
  "scan_limit",
  "executor_no_project_root",
  "executor_project_root_mismatch",
]);

/** 資料夾在哪裡被拒絕的原因（ADR-0378），兩種語言都有自己的說明。 */
const PLACE_REASONS: ReadonlySet<string> = new Set([
  "folder_required", "outside_workspace", "not_your_project", "project_has_no_owner",
  "folders_unknown", "left_for_computer", "left_by_someone_else", "place_unknown",
]);

/** 在專案頁要說得更清楚的錯誤碼。 */
const PLACE_CODES: ReadonlySet<ErrorCode> = new Set<ErrorCode>([
  "LOCAL_HELPER_FOLDER_NOT_LISTED", "LOCAL_HELPER_NOT_PAIRED_HUMAN", "PROJECT_PLACE_CHANGED", "AUTH_STEP_UP_REQUIRED",
]);

/** 不能建新資料夾的原因（ADR-0395）；前三個打開表單就會說。 */
const NEW_FOLDER_REASONS: ReadonlySet<string> = new Set<NonNullable<NewFolderState["reason"]>>([
  "switched_off", "no_space", "space_not_writable", "space_full", "make_failed",
]);

/** 建新資料夾時的 `fallback`。 */
export const NEW_FOLDER_FAILED = "new_folder_failed";

/** 錯誤碼自己的說明太籠統，不如一般的「存不了」。 */
const VAGUE_CODES: ReadonlySet<ErrorCode> = new Set<ErrorCode>([
  "AUTH_PERMISSION_DENIED",
  "SYSTEM_ERROR",
  "VALIDATION_ERROR",
]);

/** 存或刪專案失敗時給人看的一句話：原因的說明 → 錯誤碼的說明 → 一般的「存不了」（`fallback`）。 */
export function projectSaveFailureText(t: TFunction, failure: ProjectSaveFailure, fallback = "save_failed"): string {
  const { code, reason } = failure;
  if (code === "VALIDATION_ERROR" && reason && SPACE_REASONS.has(reason)) {
    return t(`projects.projects_view.space_reasons.${reason}`);
  }
  if (code === "PROJECT_HOME_NOT_CLEARED" && reason && HOME_REASONS.has(reason)) {
    return t(`projects.projects_view.home_reasons.${reason}`);
  }
  if (code === "PROJECT_HOME_NOT_CLEARED" && fallback === NEW_FOLDER_FAILED) return t("projects.new_folder.executor");
  if (code === "PROJECT_FOLDER_TAKEN" && fallback === NEW_FOLDER_FAILED) return t("projects.new_folder.taken");
  if (code === "VALIDATION_ERROR" && reason === "new_folder_name") return t("projects.new_folder.bad_name");
  if (code === "PROJECT_FOLDER_NOT_CREATED" && reason && NEW_FOLDER_REASONS.has(reason)) {
    return t(`projects.new_folder.reasons.${reason}`);
  }
  if (code && reason && PLACE_REASONS.has(reason)) return t(`projects.place.reasons.${reason}`);
  if (code && PLACE_CODES.has(code)) return t(`projects.place.codes.${code}`);
  if (code && !VAGUE_CODES.has(code)) return errorMsg(code);
  return t(`projects.projects_view.${fallback}`);
}
