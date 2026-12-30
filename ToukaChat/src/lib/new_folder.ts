/** 後端收的名稱最長幾個字（`utils/isolation_policy.is_skill_segment`）。 */
const MAX_FOLDER_NAME = 64;

/** 從專案名稱猜一個資料夾名稱（ADR-0397）；有英數以外的文字就不猜，讓人自己填。 */
export function suggestFolder(name: string): string {
  if (/[^\s!-~]/.test(name)) return "";
  return name.trim().replace(/\s+/g, "-").replace(/[^A-Za-z0-9_-]/g, "").replace(/^[_-]+/, "").slice(0, MAX_FOLDER_NAME);
}
