/**
 * 家對話的形象（ADR-0351 PR 4）：讀清單、抓圖、交給成品清單。ChatProvider 用。
 *
 * - 只在家對話（不是舊家、不是無痕）讀；靈魂用正式 ID。換對話或換靈魂時，上一個形象先清掉。
 * - 什麼時候讀：換對話、換帳號或後端時全部重來；任何一段對話的工作結束、回到分頁時帶 since；
 *   按「重新載入形象」不帶 since。
 * - 圖片只抓快取沒有的（以內容編號認），同時最多 MAX_IMAGE_FETCHES 張（後端每人 4 張），只收合約列的圖片類型；
 *   429 等一下再試（清單也是），409（內容換了）就不帶 since 重抓清單一次；其他失敗的圖略過、記下張數。
 * - 同時只跑一次；跑的時候又要讀，跑完再讀一次。結果只在請求時的帳號與後端還是目前的才用；
 *   換對話時舊的請求中止，換帳號或後端時還在路上的圖不寫回快取。
 * - 換上的圖組合變了（換版本、或同版本補到圖）節點就換，框重新掛載拿到新圖。
 * - 記住的檢視綁在讀到這個形象的帳號、後端、靈魂名下；帳號或後端換了，還沒存的那一次就不存。
 */
import { useEffect } from 'react';
import { create } from 'zustand';
import { useArtifacts } from './useArtifacts';
import { useWorkEnded } from './useWorkEnded';
import {
  captureRequestScope, fetchTouka, isRequestScopeCurrent, subscribeCredentialScope, type RequestScope,
} from '@/lib/connections';
import { getResponseDetailString, getResponseErrorCode, logSSOTError } from '@/lib/error_handler';
import type { ErrorCode } from '@/lib/error_codes';
import { AVATAR_ARTIFACT_ID, avatarNodeId, isAvatarImageType } from '@/lib/avatar/avatarFrame';
import { loadAvatarView, storeAvatarView, type AvatarView } from '@/lib/avatar/avatarView';
import { canonicalSoulId } from '@/lib/session_tree';
import type { AvatarImageInfo, AvatarManifest, Session } from '@/lib/types';
import i18n from '@/lib/i18n';

export const MAX_IMAGE_FETCHES = 4;
export const BUSY_RETRY_MS = 1000;
export const MAX_BUSY_RETRIES = 3;

export interface AvatarProblem {
  code: ErrorCode | undefined;
  reason?: string;
}

interface AvatarStatus {
  agentId: string | null;
  version: string | null;
  /** 目前版本的圖（名稱 → Blob）；送進形象框用。 */
  images: Readonly<Record<string, Blob>>;
  /** 讀不到形象的原因（沒設不算）。 */
  problem: AvatarProblem | null;
  /** 這個版本有幾張圖抓不到。 */
  missing: number;
  /** 清單略過的檔案：張數與原因代碼（不帶名稱）。 */
  skipped: { count: number; reasons: readonly string[] };
  /** 存框送來的檢視（綁在讀到這個形象的帳號、後端、靈魂）。 */
  saveView: (view: AvatarView) => void;
  /** 框建置時讀記住的檢視。 */
  loadView: () => AvatarView | null;
  /** 不帶 since 重讀（「重新載入形象」）。 */
  reload: () => void;
}

const noop = () => {};
const EMPTY = {
  agentId: null, version: null, images: {}, problem: null, missing: 0, skipped: { count: 0, reasons: [] },
  saveView: noop, loadView: () => null,
};
export const useAvatarStatus = create<AvatarStatus>(() => ({ ...EMPTY, reload: noop }));

/** 成品清單裡有形象才清（沒有就不寫，不通知訂閱者）。 */
function dropAvatar(): void {
  const { avatar, setAvatar } = useArtifacts.getState();
  if (avatar) setAvatar(null);
}

/** 這段對話要不要讀形象：家對話、不是舊家、不是無痕，有綁靈魂。 */
export function avatarSoulOf(session: Session | undefined, incognito: boolean): string | null {
  if (!session || !session.is_home || session.is_old_home || incognito || !session.agent_id) return null;
  return canonicalSoulId(session.agent_id);
}

type ManifestResult =
  | { kind: 'ok'; manifest: AvatarManifest }
  | { kind: 'not_set' }
  | { kind: 'busy' }
  | { kind: 'problem'; problem: AvatarProblem };

const BUSY_PROBLEM: AvatarProblem = { code: 'AVATAR_SOURCE_BUSY' };
const NETWORK_PROBLEM: AvatarProblem = { code: 'NETWORK_CONNECTION_ERROR' };

/** 一次讀取用的：帳號與後端、中止訊號、這一輪還算不算數。 */
interface Pass { scope: RequestScope; signal: AbortSignal; current: () => boolean }

async function fetchManifest(pass: Pass, agent: string, since: string | null): Promise<ManifestResult> {
  const query = new URLSearchParams(since ? { agent, since } : { agent });
  const res = await fetchTouka(pass.scope.proxyOrigin, `/v1/ui/avatar?${query}`, {
    cache: 'no-store', nonStreaming: true, requestScope: pass.scope, signal: pass.signal,
  });
  if (res.ok) return { kind: 'ok', manifest: (await res.json()) as AvatarManifest };
  const code = await getResponseErrorCode(res);
  if (code === 'AVATAR_SOURCE_NOT_SET') return { kind: 'not_set' };
  if (code === 'AVATAR_SOURCE_BUSY') return { kind: 'busy' };
  return { kind: 'problem', problem: { code, reason: await getResponseDetailString(res, 'reason') } };
}

type ImageResult = Blob | 'changed' | 'busy' | 'failed';

async function fetchImage(pass: Pass, agent: string, image: AvatarImageInfo): Promise<ImageResult> {
  const query = new URLSearchParams({ agent, name: image.name, hash: image.hash });
  const res = await fetchTouka(pass.scope.proxyOrigin, `/v1/ui/avatar/image?${query}`, {
    cache: 'no-store', nonStreaming: true, requestScope: pass.scope, signal: pass.signal,
  });
  if (res.ok) {
    const blob = await res.blob();
    return isAvatarImageType(blob.type) ? blob : 'failed';
  }
  const code = await getResponseErrorCode(res);
  return code === 'AVATAR_IMAGE_CHANGED' ? 'changed' : code === 'AVATAR_SOURCE_BUSY' ? 'busy' : 'failed';
}

const wait = (ms: number) => new Promise<void>((resolve) => { setTimeout(resolve, ms); });

/** 回 429 就等一下再試，最多 MAX_BUSY_RETRIES 次；這一輪不算數了就不再試。 */
export async function withBusyRetry<T>(pass: Pick<Pass, 'current'>, attempt: () => Promise<T>, isBusy: (result: T) => boolean): Promise<T> {
  for (let tries = 0; ; tries += 1) {
    const result = await attempt();
    if (!isBusy(result) || tries >= MAX_BUSY_RETRIES || !pass.current()) return result;
    await wait(BUSY_RETRY_MS);
    if (!pass.current()) return result; // 等的時候換了帳號或對話：不再送
  }
}

/** 抓清單裡快取沒有的圖，同時最多 MAX_IMAGE_FETCHES 張；回（名稱 → Blob、抓不到幾張、有沒有內容換了的）。 */
async function fetchImages(
  pass: Pass, agent: string, images: AvatarImageInfo[], cache: Map<string, Blob>,
): Promise<{ found: Record<string, Blob>; missing: number; changed: boolean }> {
  const found: Record<string, Blob> = {};
  let missing = 0;
  let changed = false;
  const queue = [...images];
  const worker = async () => {
    for (let image = queue.shift(); image && pass.current(); image = queue.shift()) {
      const cached = cache.get(image.hash);
      const result = cached ?? (await withBusyRetry(pass, () => fetchImage(pass, agent, image), (r) => r === 'busy'));
      if (!pass.current()) return; // 換帳號或後端、換對話：不寫回快取
      if (typeof result !== 'string') {
        cache.set(image.hash, result);
        found[image.name] = result;
      } else {
        missing += 1;
        changed ||= result === 'changed';
      }
    }
  };
  await Promise.all(Array.from({ length: Math.min(MAX_IMAGE_FETCHES, images.length) }, worker));
  return { found, missing, changed };
}

/** 換上的圖組合：版本加上每張圖的名稱與內容編號（名稱排序）。 */
function shownKey(manifest: AvatarManifest, found: Record<string, Blob>): string {
  const hashes = new Map((manifest.images ?? []).map((image) => [image.name, image.hash]));
  return JSON.stringify([manifest.version, Object.keys(found).sort().map((name) => [name, hashes.get(name)])]);
}

function skippedOf(manifest: AvatarManifest): AvatarStatus['skipped'] {
  const skipped = manifest.skipped ?? [];
  return { count: skipped.length, reasons: [...new Set(skipped.map((item) => item.reason))].sort() };
}

/** 一段家對話的讀取器：同時只跑一次，跑的時候又要讀就跑完再讀。 */
function createLoader(agent: string, sessionId: string) {
  const cache = new Map<string, Blob>(); // 內容編號 → Blob，只留目前清單裡的
  let version: string | null = null;
  let shown: string | null = null;
  let round = 0;
  let running = false;
  let again: 'since' | 'full' | null = null;
  let stopped = false;
  let epoch = 0; // 換帳號或後端就加一：還在路上的那一輪不算數
  let controller = new AbortController();

  const apply = (scope: RequestScope, manifest: AvatarManifest, found: Record<string, Blob>, missing: number) => {
    const keep = new Set((manifest.images ?? []).map((image) => image.hash));
    for (const hash of [...cache.keys()]) if (!keep.has(hash)) cache.delete(hash);
    version = manifest.version;
    const key = shownKey(manifest, found);
    if (key !== shown) {
      shown = key;
      round += 1;
    }
    useAvatarStatus.setState({
      agentId: agent, version, images: found, problem: null, missing, skipped: skippedOf(manifest),
      saveView: (view) => { if (isRequestScopeCurrent(scope)) storeAvatarView(scope, agent, view); },
      loadView: () => (isRequestScopeCurrent(scope) ? loadAvatarView(scope, agent) : null),
    });
    useArtifacts.getState().setAvatar({
      id: AVATAR_ARTIFACT_ID, title: i18n.t('artifacts.avatar.title'), type: 'react', content: manifest.content ?? '',
      nodeId: avatarNodeId(manifest.version, round), sessionId,
    });
  };

  const clear = (problem: AvatarProblem | null) => {
    version = null;
    shown = null;
    cache.clear();
    useAvatarStatus.setState({ ...EMPTY, agentId: agent, problem });
    dropAvatar();
  };

  const once = async (since: string | null, retried: boolean): Promise<void> => {
    const scope = captureRequestScope();
    if (!scope) return;
    const startedAt = epoch;
    const pass: Pass = {
      scope, signal: controller.signal,
      current: () => !stopped && epoch === startedAt && isRequestScopeCurrent(scope),
    };
    const result = await withBusyRetry(pass, () => fetchManifest(pass, agent, since), (r) => r.kind === 'busy');
    if (!pass.current()) return;
    if (result.kind === 'busy') {
      useAvatarStatus.setState({ problem: BUSY_PROBLEM }); // 手上的形象留著；下一次時機再讀
      return;
    }
    if (result.kind !== 'ok') {
      clear(result.kind === 'problem' ? result.problem : null);
      return;
    }
    const { manifest } = result;
    if (manifest.agent_id !== agent) return;
    if (!manifest.changed) {
      if (useAvatarStatus.getState().problem !== null) useAvatarStatus.setState({ problem: null }); // 讀得到了
      return;
    }
    const images = await fetchImages(pass, agent, manifest.images ?? [], cache);
    if (!pass.current()) return;
    if (images.changed && !retried) {
      await once(null, true); // 讀的時候有圖換了：不帶 since 重抓清單一次
      return;
    }
    apply(scope, manifest, images.found, images.missing);
  };

  const request = (full: boolean): void => {
    if (stopped) return;
    if (running) {
      again = full || again === 'full' ? 'full' : 'since';
      return;
    }
    running = true;
    const startedAt = epoch;
    void once(full ? null : version, false)
      .catch((error: unknown) => {
        if (stopped || epoch !== startedAt) return; // 中止或換了帳號：不是錯
        logSSOTError(error, 'useAvatarSync');
        useAvatarStatus.setState({ problem: NETWORK_PROBLEM }); // 手上的形象留著，形象列說讀不到
      })
      .finally(() => {
        running = false;
        const next = again;
        again = null;
        if (next !== null) request(next === 'full');
      });
  };

  return {
    request,
    /** 換帳號或後端：快取、版本都不帶過去，還在路上的請求中止、不算數。 */
    reset: () => {
      epoch += 1;
      controller.abort();
      controller = new AbortController();
      cache.clear();
      version = null;
      shown = null;
    },
    /** 換對話或靈魂：中止還在路上的請求。 */
    stop: () => {
      stopped = true;
      controller.abort();
    },
  };
}

export function useAvatarSync({ session, incognito }: { session: Session | undefined; incognito: boolean }): void {
  const agent = avatarSoulOf(session, incognito);
  const sessionId = session?.id;

  useEffect(() => {
    // 換對話或靈魂：上一個形象不留到新的讀到為止
    dropAvatar();
    if (agent === null || sessionId === undefined) {
      useAvatarStatus.setState({ ...EMPTY, reload: noop });
      return;
    }
    const loader = createLoader(agent, sessionId);
    const fresh = () => useAvatarStatus.setState({ ...EMPTY, agentId: agent, reload: () => loader.request(true) });
    fresh();
    loader.request(true);
    const onVisible = () => { if (document.visibilityState === 'visible') loader.request(false); };
    document.addEventListener('visibilitychange', onVisible);
    // 任何一段對話的工作結束：帶 since 再讀（靈魂可能在別段對話改了形象）
    const unsubscribeWork = useWorkEnded.subscribe(() => loader.request(false));
    const unsubscribeScope = subscribeCredentialScope(() => {
      loader.reset();
      fresh();
      dropAvatar();
      loader.request(true);
    });
    return () => {
      loader.stop();
      document.removeEventListener('visibilitychange', onVisible);
      unsubscribeWork();
      unsubscribeScope();
    };
  }, [agent, sessionId]);
}
