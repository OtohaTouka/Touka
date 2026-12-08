import { create } from 'zustand';

export type ArtifactType = 'web' | 'react' | 'mermaid' | 'markdown' | 'code';

export interface Artifact {
  id: string;
  title: string;
  type: ArtifactType;
  content: string;
  language?: string;
  /** 來源回覆的節點 id；串流中還沒綁到節點時沒有。 */
  nodeId?: string;
  /** 這個成品屬於哪段對話（ADR-0348 修訂 B1）：對話狀態只送給目前這段對話的成品。 */
  sessionId?: string;
}

/** 認同一個成品用的鍵：來源回覆、種類、內容，B1 起也比對話（串流中加的成品重新擷取後 id 會換，不能拿 id 來認）。 */
export type ArtifactKey = Pick<Artifact, 'type' | 'content'> & { nodeId?: string; sessionId?: string };

const sameArtifact = (a: Omit<Artifact, 'id'>, key: ArtifactKey): boolean =>
  a.type === key.type && a.content === key.content && (key.nodeId === undefined || a.nodeId === key.nodeId)
  && (key.sessionId === undefined || a.sessionId === key.sessionId);

/**
 * 重新擷取後選哪一個（清單一律舊的在前）：
 * 回覆結束指定的那個（最後一個符合的）→ 原本選的那個（來源回覆、對話也要相同）→ 最新的。
 */
function pickSelection(
  list: Artifact[], pending: ArtifactKey | null, previous: Artifact | undefined,
): { chosen: Artifact | undefined; pendingLeft: ArtifactKey | null } {
  const matchPending = pending ? list.filter((a) => sameArtifact(a, pending)).at(-1) : undefined;
  if (matchPending) return { chosen: matchPending, pendingLeft: null };
  const keep = previous?.nodeId !== undefined
    ? list.find((a) => sameArtifact(a, previous))
    : undefined;
  return { chosen: keep ?? list.at(-1), pendingLeft: pending };
}

const newArtifactId = () => Math.random().toString(36).substring(2, 9);

/**
 * 重新擷取時沿用舊編號：來源回覆、種類、內容、對話都相同的就是同一個成品，id 不換，
 * 預覽框才不會因 key 改變而重新掛載（React 成品的狀態不歸零）。串流中加的沒有來源回覆，一律給新 id。
 */
function keepIds(previous: Artifact[], incoming: Omit<Artifact, 'id'>[]): Artifact[] {
  const used = new Set<string>();
  return incoming.map((a) => {
    const old = a.nodeId === undefined ? undefined
      : previous.find((p) => !used.has(p.id) && sameArtifact(p, { type: a.type, content: a.content, nodeId: a.nodeId, sessionId: a.sessionId }));
    if (!old) return { ...a, id: newArtifactId() };
    used.add(old.id);
    return { ...a, id: old.id };
  });
}

const sameFields = (a: Artifact, b: Artifact): boolean =>
  a.id === b.id && a.title === b.title && a.type === b.type && a.content === b.content
  && a.language === b.language && a.nodeId === b.nodeId && a.sessionId === b.sessionId;

interface ArtifactState {
  artifacts: Artifact[];
  /**
   * 家對話的形象（ADR-0351 PR 4）：另外放，不在 `artifacts` 裡、不參與編號，重新擷取不會洗掉；
   * 選它時 `currentArtifactId` 是它的 id。由形象的同步 hook 設定與清掉。
   */
  avatar: Artifact | null;
  currentArtifactId: string | null;
  isOpen: boolean;
  activeTab: 'system' | 'artifacts' | 'project' | 'mission' | 'debug';
  /** 回覆結束時要選的成品；下一次重新擷取出現了就選它，沒出現就留到出現、清空或換對話為止。 */
  pendingSelection: ArtifactKey | null;

  // Actions
  addArtifact: (artifact: Omit<Artifact, 'id'>) => string;
  setCurrentArtifact: (id: string) => void;
  setIsOpen: (open: boolean) => void;
  setActiveTab: (tab: 'system' | 'artifacts' | 'project' | 'mission' | 'debug') => void;
  updateArtifact: (id: string, content: string) => void;
  clearArtifacts: (scopeReset?: boolean) => void;
  loadArtifacts: (artifacts: Omit<Artifact, 'id'>[]) => void;
  selectWhenLoaded: (key: ArtifactKey | null) => void;
  isManuallyClosed: boolean;
  setManuallyClosed: (closed: boolean) => void;
  /** 設定或清掉形象：新出現（或換了對話）時選它；本來選著形象時換版本照樣選著；清掉時改選最新的成品。 */
  setAvatar: (avatar: Artifact | null) => void;
}

export const useArtifacts = create<ArtifactState>((set) => ({
  artifacts: [],
  avatar: null,
  currentArtifactId: null,
  isOpen: false,
  activeTab: 'system',
  pendingSelection: null,
  isManuallyClosed: false,

  // 清單一律舊的在前：新的加在最後，編號 1～N 由舊到新（artifact-feedback PR 1）
  addArtifact: (artifactData) => {
    const id = newArtifactId();
    const newArtifact = { ...artifactData, id };

    set((state) => ({
      artifacts: [...state.artifacts, newArtifact],
      currentArtifactId: id,
      isOpen: state.isManuallyClosed ? state.isOpen : true,
      activeTab: 'artifacts',
    }));
    
    return id;
  },

  setCurrentArtifact: (id) => set((state) => ({ 
    currentArtifactId: id, 
    activeTab: 'artifacts', 
    isOpen: state.isManuallyClosed ? state.isOpen : true 
  })),
  setIsOpen: (open) => set({ isOpen: open, isManuallyClosed: !open }),
  setActiveTab: (tab) => set({ activeTab: tab }),
  updateArtifact: (id, content) => set((state) => ({
    artifacts: state.artifacts.map(a => a.id === id ? { ...a, content } : a)
  })),
  clearArtifacts: (scopeReset = false) => set((state) => ({
    artifacts: [], pendingSelection: null,
    currentArtifactId: !scopeReset && state.avatar && state.currentArtifactId === state.avatar.id ? state.avatar.id : null,
    ...(scopeReset ? { avatar: null, isOpen: false, activeTab: 'system' as const, isManuallyClosed: false } : {}),
  })),
  loadArtifacts: (newArtifacts) => set((state) => {
    const mapped = keepIds(state.artifacts, newArtifacts);
    const unchanged = mapped.length === state.artifacts.length && mapped.every((a, i) => sameFields(a, state.artifacts[i]));
    const artifacts = unchanged ? state.artifacts : mapped;
    const previous = state.artifacts.find((a) => a.id === state.currentArtifactId);
    const { chosen, pendingLeft } = pickSelection(artifacts, state.pendingSelection, previous);
    // 選著形象時照樣選著，除非回覆結束指定的成品出現了（ADR-0351 PR 4）
    const avatarSelected = state.avatar !== null && state.currentArtifactId === state.avatar.id;
    const pendingMet = state.pendingSelection !== null && pendingLeft === null;
    const currentArtifactId = avatarSelected && !pendingMet ? state.currentArtifactId : chosen?.id ?? null;
    // 什麼都沒變就回傳原本的 state：不通知訂閱者，畫面不重畫（每打一個字都會重新擷取一次）
    if (unchanged && currentArtifactId === state.currentArtifactId && pendingLeft === state.pendingSelection) return state;
    return { artifacts, currentArtifactId, pendingSelection: pendingLeft };
  }),
  selectWhenLoaded: (key) => set((state) => (key === null && state.pendingSelection === null ? state : { pendingSelection: key })),
  setManuallyClosed: (closed) => set({ isManuallyClosed: closed }),
  setAvatar: (avatar) => set((state) => {
    const selected = state.avatar !== null && state.currentArtifactId === state.avatar.id;
    if (avatar === null) {
      if (state.avatar === null) return state;
      return { avatar: null, currentArtifactId: selected ? state.artifacts.at(-1)?.id ?? null : state.currentArtifactId };
    }
    const fresh = state.avatar === null || state.avatar.sessionId !== avatar.sessionId;
    if (!fresh && sameFields(state.avatar as Artifact, avatar)) return state;
    return { avatar, currentArtifactId: fresh || selected ? avatar.id : state.currentArtifactId };
  }),
}));
