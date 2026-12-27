import { getLocalStorageItem, setLocalStorageItem } from "@/hooks/useLocalStorage";

/**
 * 每段對話選的思考強度（ADR-0363 PR 7）：只存在這個瀏覽器；沒選就不送，用廠商預設。
 * 能選哪些等級由後端說（`useEffortLevels`）；換了不收的模型，後端會略過。
 */
const EFFORT_KEY = "touka_effort";
export const MAX_REMEMBERED = 200;

const saved = () => getLocalStorageItem<Record<string, string> | null>(EFFORT_KEY, null) ?? {};

export function effortOf(sessionId: string): string | undefined {
  return saved()[sessionId];
}

/** 記下這段對話的選擇；沒給等級就是改回預設。太多時忘掉最舊的。 */
export function rememberEffort(sessionId: string, level?: string): void {
  const others = Object.entries(saved()).filter(([id]) => id !== sessionId).slice(1 - MAX_REMEMBERED);
  setLocalStorageItem(EFFORT_KEY, Object.fromEntries(level ? [...others, [sessionId, level]] : others));
}
