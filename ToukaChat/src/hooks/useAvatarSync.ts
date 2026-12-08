/**
 * 家對話的形象（ADR-0351 PR 4）：讀清單、抓圖、交給成品清單。ChatProvider 用。
 *
 * - 只在家對話（不是舊家、不是無痕）讀；靈魂用正式 ID。
 * - 什麼時候讀：換對話、換帳號或後端時全部重來；回覆結束、回到分頁時帶 since；按「重新載入形象」不帶 since。
 * - 圖片只抓快取沒有的（以內容編號認），同時最多 MAX_IMAGE_FETCHES 張（後端每人 4 張）；429 等一下再試，
 *   409（內容換了）就不帶 since 重抓清單一次；其他失敗的圖略過、記下張數。
 * - 同時只跑一次；跑的時候又要讀，跑完再讀一次。結果只在請求時的帳號與後端還是目前的才用。
 */
import { useEffect, useRef } from 'react';
import { create } from 'zustand';
import { useArtifacts } from './useArtifacts';
import {
  captureRequestScope, fetchTouka, isRequestScopeCurrent, subscribeCredentialScope, type RequestScope,
} from '@/lib/connections';
import { getResponseDetailString, getResponseErrorCode, logSSOTError } from '@/lib/error_handler';
import type { ErrorCode } from '@/lib/error_codes';
import { AVATAR_ARTIFACT_ID, avatarNodeId } from '@/lib/avatar/avatarFrame';
import { canonicalSoulId } from '@/lib/session_tree';
import type { AvatarImageInfo, AvatarManifest, Session } from '@/lib/types';
import i18n from '@/lib/i18n';

export const MAX_IMAGE_FETCHES = 4;
export const BUSY_RETRY_MS = 1000;
const MAX_BUSY_RETRIES = 3;

export interface AvatarProblem {
  code: ErrorCode | undefined;
  reason?: string;
}

interface AvatarStatus {
  agentId: string | null;
  version: string | null;
  /** 目前版本的圖（名稱 → Blob）；送進形象框用。 */
  images: Readonly<Record<string, Blob>>;
  /** 讀不到形象的原因（沒設不算）；有形象時是 null。 */
  problem: AvatarProblem | null;
  /** 這個版本有幾張圖抓不到。 */
  missing: number;
  /** 不帶 since 重讀（「重新載入形象」）。 */
  reload: () => void;
}

const EMPTY = { agentId: null, version: null, images: {}, problem: null, missing: 0 };
export const useAvatarStatus = create<AvatarStatus>(() => ({ ...EMPTY, reload: () => {} }));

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

async function fetchManifest(scope: RequestScope, agent: string, since: string | null): Promise<ManifestResult> {
  const query = new URLSearchParams(since ? { agent, since } : { agent });
  const res = await fetchTouka(scope.proxyOrigin, `/v1/ui/avatar?${query}`, {
    cache: 'no-store', nonStreaming: true, requestScope: scope,
  });
  if (res.ok) return { kind: 'ok', manifest: (await res.json()) as AvatarManifest };
  const code = await getResponseErrorCode(res);
  if (code === 'AVATAR_SOURCE_NOT_SET') return { kind: 'not_set' };
  if (code === 'AVATAR_SOURCE_BUSY') return { kind: 'busy' };
  return { kind: 'problem', problem: { code, reason: await getResponseDetailString(res, 'reason') } };
}

type ImageResult = Blob | 'changed' | 'busy' | 'failed';

async function fetchImage(scope: RequestScope, agent: string, image: AvatarImageInfo): Promise<ImageResult> {
  const query = new URLSearchParams({ agent, name: image.name, hash: image.hash });
  const res = await fetchTouka(scope.proxyOrigin, `/v1/ui/avatar/image?${query}`, {
    cache: 'no-store', nonStreaming: true, requestScope: scope,
  });
  if (res.ok) {
    const blob = await res.blob();
    return blob.type.startsWith('image/') ? blob : 'failed';
  }
  const code = await getResponseErrorCode(res);
  return code === 'AVATAR_IMAGE_CHANGED' ? 'changed' : code === 'AVATAR_SOURCE_BUSY' ? 'busy' : 'failed';
}

const wait = (ms: number) => new Promise<void>((resolve) => { setTimeout(resolve, ms); });

async function fetchWithRetry(scope: RequestScope, agent: string, image: AvatarImageInfo): Promise<ImageResult> {
  for (let attempt = 0; ; attempt += 1) {
    const result = await fetchImage(scope, agent, image);
    if (result !== 'busy' || attempt >= MAX_BUSY_RETRIES) return result;
    await wait(BUSY_RETRY_MS);
  }
}

/** 抓清單裡快取沒有的圖，同時最多 MAX_IMAGE_FETCHES 張；回（名稱 → Blob、抓不到幾張、有沒有內容換了的）。 */
async function fetchImages(
  scope: RequestScope, agent: string, images: AvatarImageInfo[], cache: Map<string, Blob>,
): Promise<{ found: Record<string, Blob>; missing: number; changed: boolean }> {
  const found: Record<string, Blob> = {};
  let missing = 0;
  let changed = false;
  const queue = [...images];
  const worker = async () => {
    for (let image = queue.shift(); image; image = queue.shift()) {
      const cached = cache.get(image.hash);
      const result = cached ?? (await fetchWithRetry(scope, agent, image));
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

/** 一段家對話的讀取器：同時只跑一次，跑的時候又要讀就跑完再讀。 */
function createLoader(agent: string, sessionId: string) {
  const cache = new Map<string, Blob>(); // 內容編號 → Blob，只留目前清單裡的
  let version: string | null = null;
  let running = false;
  let again: 'since' | 'full' | null = null;
  let stopped = false;

  const apply = (manifest: AvatarManifest, found: Record<string, Blob>, missing: number) => {
    const keep = new Set((manifest.images ?? []).map((image) => image.hash));
    for (const hash of [...cache.keys()]) if (!keep.has(hash)) cache.delete(hash);
    version = manifest.version;
    useAvatarStatus.setState({ agentId: agent, version, images: found, problem: null, missing });
    useArtifacts.getState().setAvatar({
      id: AVATAR_ARTIFACT_ID, title: i18n.t('artifacts.avatar.title'), type: 'react', content: manifest.content ?? '',
      nodeId: avatarNodeId(manifest.version), sessionId,
    });
  };

  const clear = (problem: AvatarProblem | null) => {
    version = null;
    cache.clear();
    useAvatarStatus.setState({ ...EMPTY, agentId: agent, problem });
    dropAvatar();
  };

  const once = async (since: string | null, retried: boolean): Promise<void> => {
    const scope = captureRequestScope();
    if (!scope) return;
    const result = await fetchManifest(scope, agent, since);
    if (stopped || !isRequestScopeCurrent(scope)) return;
    if (result.kind === 'busy') return; // 別的分頁正在讀；下一次時機再讀
    if (result.kind !== 'ok') {
      clear(result.kind === 'problem' ? result.problem : null);
      return;
    }
    const { manifest } = result;
    if (!manifest.changed || manifest.agent_id !== agent) return;
    const images = await fetchImages(scope, agent, manifest.images ?? [], cache);
    if (stopped || !isRequestScopeCurrent(scope)) return;
    if (images.changed && !retried) {
      await once(null, true); // 讀的時候有圖換了：不帶 since 重抓清單一次
      return;
    }
    apply(manifest, images.found, images.missing);
  };

  const request = (full: boolean): void => {
    if (stopped) return;
    if (running) {
      again = full || again === 'full' ? 'full' : 'since';
      return;
    }
    running = true;
    void once(full ? null : version, false)
      .catch((error: unknown) => logSSOTError(error, 'useAvatarSync'))
      .finally(() => {
        running = false;
        const next = again;
        again = null;
        if (next !== null) request(next === 'full');
      });
  };

  return {
    request,
    /** 換帳號或後端：快取與版本都不帶過去。 */
    reset: () => { cache.clear(); version = null; },
    stop: () => { stopped = true; },
  };
}

export function useAvatarSync({ session, incognito, isSending }: {
  session: Session | undefined;
  incognito: boolean;
  isSending: boolean;
}): void {
  const agent = avatarSoulOf(session, incognito);
  const sessionId = session?.id;
  const loader = useRef<ReturnType<typeof createLoader> | null>(null);

  useEffect(() => {
    if (agent === null || sessionId === undefined) {
      useAvatarStatus.setState({ ...EMPTY, reload: () => {} });
      dropAvatar();
      return;
    }
    const current = createLoader(agent, sessionId);
    loader.current = current;
    useAvatarStatus.setState({ ...EMPTY, agentId: agent, reload: () => current.request(true) });
    current.request(true);
    const onVisible = () => { if (document.visibilityState === 'visible') current.request(false); };
    document.addEventListener('visibilitychange', onVisible);
    const unsubscribe = subscribeCredentialScope(() => {
      current.reset();
      useAvatarStatus.setState({ ...EMPTY, agentId: agent, reload: () => current.request(true) });
      dropAvatar();
      current.request(true);
    });
    return () => {
      current.stop();
      if (loader.current === current) loader.current = null;
      document.removeEventListener('visibilitychange', onVisible);
      unsubscribe();
    };
  }, [agent, sessionId]);

  // 回覆結束：帶 since 再讀（靈魂這一輪可能改了形象）
  const wasSending = useRef(isSending);
  useEffect(() => {
    if (wasSending.current && !isSending) loader.current?.request(false);
    wasSending.current = isSending;
  }, [isSending]);
}
