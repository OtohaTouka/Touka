/**
 * 用登入身分抓圖來顯示（ADR-0386）。收 API 路徑，不認得專案；要看的人不只一處時共用同一次。
 *
 * - 一律變成 `data:` 網址，只收 TYPES：`blob:` 的 SVG 在新分頁打開會是 Touka 的身分。
 * - 同時最多 MAX_PICTURE_FETCHES 張；沒人要了就中止。429 等一下再試，和形象的圖用同一套。
 * - 有工作結束、放大、再試一次時帶版本去問有沒有換過；每張記下上次問的時候工作結束過幾次，
 *   那時不在畫面上的圖，回來時就知道要再問一次。
 * - 明確被拒就拿掉圖；連不上時已經顯示的留著。帳號或後端換了全部清掉，還在畫面上的重抓。
 * - 向量圖畫之前在瀏覽器裡留記號：內容太重的能讓整個分頁停住，重新整理又自動畫一次，使用者就進不來了。
 *   記號還在的先不畫，按「再試一次」才畫。拿掉的時機見 finished。
 */
import { useEffect } from 'react';
import { create } from 'zustand';
import { captureRequestScope, fetchTouka, subscribeCredentialScope, type RequestScope } from '@/lib/connections';
import { getResponseDetailString, logSSOTError } from '@/lib/error_handler';
import { withBusyRetry } from './useAvatarSync';
import { getLocalStorageItem, removeLocalStorageItem, setLocalStorageItem } from './useLocalStorage';
import { useWorkEnded } from './useWorkEnded';

export const MAX_PICTURE_FETCHES = 3;
/** 看過的圖最多留這麼多字；還在畫面上的不算進來丟。 */
export const MAX_PICTURE_MEMORY = 64 * 1024 * 1024;
const TYPES = new Set(['image/png', 'image/jpeg', 'image/webp', 'image/gif', 'image/svg+xml']);
export const isVector = (url?: string) => url?.startsWith('data:image/svg+xml') === true;
/** 記號的鍵：這張向量圖開始畫了、還沒畫好。 */
const drawing = (path: string) => `touka_picture_drawing:${path}`;
const REASONS = ['missing', 'too_large', 'not_image', 'not_allowed'] as const;

export type PictureProblem = (typeof REASONS)[number] | 'forbidden' | 'on_computer' | 'unavailable' | 'broken' | 'stalled';

interface SignedPicture {
  url?: string;
  problem?: PictureProblem;
  version?: string;
  modifiedAt?: number;
  size?: { width: number; height: number };
  /** 上次問的時候 `useWorkEnded` 的 `count`。 */
  checked: number;
}

/** API 路徑 → 圖；越後面越晚用到。 */
const usePictures = create<Readonly<Record<string, SignedPicture>>>(() => ({}));
const wanted = new Map<string, number>();
const running = new Map<string, AbortController>();
let queue: string[] = [];
let listening = false;

/** 這一頁留了記號、還不知道會不會停住的向量圖；自己留的不擋自己：還能處理新的回答，就不是停住。 */
const unfinished = new Set<string>();

/** 不會停住了，拿掉自己留的記號。載入事件、畫格都不算數（遮罩那類都過了才停住）；算數的見 watchDrawing。 */
function finished(path: string): void {
  if (unfinished.delete(path)) removeLocalStorageItem(drawing(path));
}

/** 停住的網頁做不到的兩件事：說這張已經畫到螢幕上（Element Timing，有的瀏覽器沒有）、處理離開這一頁。 */
function watchDrawing(): void {
  const leave = () => unfinished.forEach(finished);
  window.addEventListener('pagehide', leave);
  document.addEventListener('visibilitychange', () => { if (document.hidden) leave(); });
  if (!PerformanceObserver.supportedEntryTypes?.includes('element')) return;
  new PerformanceObserver((list) => list.getEntries().forEach((entry) => {
    finished((entry as PerformanceEntry & { identifier: string }).identifier);
  })).observe({ type: 'element' });
}

function put(path: string, picture?: SignedPicture): void {
  const { [path]: _before, ...rest } = usePictures.getState();
  const next: Record<string, SignedPicture> = picture ? { ...rest, [path]: picture } : rest;
  let held = Object.values(next).reduce((sum, one) => sum + (one.url?.length ?? 0), 0);
  for (const old of Object.keys(next)) {
    if (held <= MAX_PICTURE_MEMORY) break;
    if (wanted.has(old)) continue;
    held -= next[old].url?.length ?? 0;
    delete next[old];
  }
  usePictures.setState(next, true);
}

function asDataUrl(blob: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result as string);
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(blob);
  });
}

async function refusal(res: Response): Promise<PictureProblem> {
  if (res.status === 403) return 'forbidden';
  if (res.status === 409) return 'on_computer';
  if (res.status !== 422) return 'unavailable';
  const reason = await getResponseDetailString(res, 'reason');
  return REASONS.find((known) => known === reason) ?? 'not_allowed';
}

async function read(path: string, scope: RequestScope, abort: AbortController): Promise<void> {
  const before = usePictures.getState()[path];
  const checked = useWorkEnded.getState().count;
  const mine = () => running.get(path) === abort;
  let next: SignedPicture = { checked, problem: 'unavailable' };
  try {
    const since = before?.version ? `&${new URLSearchParams({ since: before.version })}` : '';
    const res = await withBusyRetry({ current: mine }, () => fetchTouka(scope.proxyOrigin, path + since, {
      cache: 'no-store', nonStreaming: true, requestScope: scope, signal: abort.signal,
    }), (answer) => answer.status === 429);
    const type = res.headers.get('Content-Type') ?? '';
    if (before && res.status === 204) next = { ...(usePictures.getState()[path] ?? before), checked };
    else if (!res.ok) next = { checked, problem: await refusal(res) };
    else if (TYPES.has(type)) {
      next = {
        checked, size: before?.size, // 新圖解出來之前先用舊的長寬，畫面不跳
        url: await asDataUrl(new Blob([await res.arrayBuffer()], { type })),
        version: res.headers.get('X-Touka-Image-Version') ?? undefined,
        modifiedAt: Date.parse(res.headers.get('Last-Modified') ?? '') || undefined,
      };
    }
  } catch (error) {
    if (mine()) logSSOTError(error, 'useSignedPicture');
  }
  if (!mine()) return; // 沒人要了，或換了帳號：不寫回
  running.delete(path);
  if (isVector(next.url) && next.url !== before?.url) {
    if (!unfinished.has(path) && getLocalStorageItem(drawing(path), false)) next = { checked, problem: 'stalled' };
    else {
      setLocalStorageItem(drawing(path), true);
      unfinished.add(path);
    }
  }
  if (next.problem !== 'unavailable' || !before?.url) put(path, next);
  start();
}

function start(): void {
  const scope = captureRequestScope();
  while (scope && running.size < MAX_PICTURE_FETCHES && queue.length > 0) {
    const path = queue.shift() as string;
    const abort = new AbortController();
    running.set(path, abort);
    void read(path, scope, abort);
  }
}

function ask(path: string): void {
  if (!running.has(path) && !queue.includes(path)) queue.push(path);
  start();
}

function stop(path: string): void {
  queue = queue.filter((one) => one !== path);
  running.get(path)?.abort();
  running.delete(path);
}

function startOver(): void {
  [...running.keys()].forEach(stop);
  usePictures.setState({}, true);
  queue = [...wanted.keys()];
  start();
}

/** 有人要看這張；回傳的函式說不要了。重掛時是同一刻放掉又要，所以晚一點才中止。 */
function want(path: string): () => void {
  if (!listening) {
    subscribeCredentialScope(startOver);
    watchDrawing();
  }
  listening = true;
  wanted.set(path, (wanted.get(path) ?? 0) + 1);
  return () => {
    const left = (wanted.get(path) ?? 1) - 1;
    if (left > 0) wanted.set(path, left);
    else wanted.delete(path);
    setTimeout(() => {
      if (wanted.has(path)) return;
      stop(path);
      finished(path); // 還沒畫好就捲走，不是停住
      put(path, usePictures.getState()[path]); // 剛離開的排到最後，超過上限就從最久沒用的丟
      start();
    });
  };
}

/** `enabled`：現在就要（例如已經捲到）；還沒要時，手上有的照樣給。`recheck`：一打開就再問一次。 */
export function useSignedPicture(path: string, { enabled, recheck = false }: { enabled: boolean; recheck?: boolean }) {
  const picture = usePictures((all) => all[path]) as SignedPicture | undefined;
  const count = useWorkEnded((state) => state.count);
  useEffect(() => (enabled ? want(path) : undefined), [path, enabled]);
  useEffect(() => {
    if (enabled && (!picture || picture.checked < count)) ask(path);
  }, [path, enabled, picture, count]);
  useEffect(() => {
    if (enabled && recheck) ask(path);
  }, [path, enabled, recheck]);
  return {
    picture,
    paintMark: { elementtiming: path }, // 放在 `<img>` 上，瀏覽器才會說這張畫好了
    retry: () => {
      if (!picture?.url) put(path); // 換回「正在讀圖」，看得出有在試
      removeLocalStorageItem(drawing(path));
      ask(path);
    },
    loaded: ({ naturalWidth: width, naturalHeight: height }: HTMLImageElement) => {
      if (document.hidden) finished(path); // 背景的分頁不畫
      if (picture && width && height) put(path, { ...picture, size: { width, height } });
    },
    broken: () => {
      finished(path);
      if (picture) put(path, { ...picture, url: undefined, problem: 'broken' });
    },
  };
}
