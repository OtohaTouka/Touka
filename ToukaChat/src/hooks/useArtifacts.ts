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
}

/** 認同一個成品用的鍵：來源回覆、種類、內容（id 每次重新擷取都會換，不能拿來認）。 */
export type ArtifactKey = Pick<Artifact, 'type' | 'content'> & { nodeId?: string };

const sameArtifact = (a: Omit<Artifact, 'id'>, key: ArtifactKey): boolean =>
  a.type === key.type && a.content === key.content && (key.nodeId === undefined || a.nodeId === key.nodeId);

/**
 * 重新擷取後選哪一個（清單一律舊的在前）：
 * 回覆結束指定的那個（最後一個符合的）→ 原本選的那個（來源回覆也要相同）→ 最新的。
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

export interface MissionTask {
  id: string;
  description: string;
  status: 'TODO' | 'DOING' | 'DONE' | 'FAILED' | 'BLOCKED';
  dependencies: string[];
  artifact_ref?: string;
  artifact_refs?: string[];
}

export interface MissionData {
  mission_id: string;
  goal: string;
  agent_id: string;
  status: string;
  tasks: MissionTask[];
  // 後端 /v1/ui/mission 的 model_dump 含 metadata；dispatch_callbacks: task_id -> callback_token
  // （= 已分派給外部 AI、等待回呼的任務）。
  metadata?: { dispatch_callbacks?: Record<string, string> };
}

interface ArtifactState {
  artifacts: Artifact[];
  currentArtifactId: string | null;
  isOpen: boolean;
  activeTab: 'system' | 'artifacts' | 'project' | 'mission' | 'debug';
  missionData: MissionData | null;
  /** 回覆結束時要選的成品；下一次重新擷取出現了就選它，沒出現就留到出現或清空為止。 */
  pendingSelection: ArtifactKey | null;

  // Actions
  addArtifact: (artifact: Omit<Artifact, 'id'>) => string;
  setCurrentArtifact: (id: string) => void;
  setIsOpen: (open: boolean) => void;
  setActiveTab: (tab: 'system' | 'artifacts' | 'project' | 'mission' | 'debug') => void;
  setMissionData: (data: MissionData | null) => void;
  updateArtifact: (id: string, content: string) => void;
  clearArtifacts: (scopeReset?: boolean) => void;
  loadArtifacts: (artifacts: Omit<Artifact, 'id'>[]) => void;
  selectWhenLoaded: (key: ArtifactKey) => void;
  isManuallyClosed: boolean;
  setManuallyClosed: (closed: boolean) => void;
}

export const useArtifacts = create<ArtifactState>((set) => ({
  artifacts: [],
  currentArtifactId: null,
  isOpen: false,
  activeTab: 'system',
  missionData: null,
  pendingSelection: null,
  isManuallyClosed: false,

  // 清單一律舊的在前：新的加在最後，編號 1～N 由舊到新（artifact-feedback PR 1）
  addArtifact: (artifactData) => {
    const id = Math.random().toString(36).substring(2, 9);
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
  setMissionData: (data) => set({ missionData: data }),
  updateArtifact: (id, content) => set((state) => ({
    artifacts: state.artifacts.map(a => a.id === id ? { ...a, content } : a)
  })),
  clearArtifacts: (scopeReset = false) => set({
    artifacts: [], currentArtifactId: null, pendingSelection: null,
    ...(scopeReset ? { missionData: null, isOpen: false, activeTab: 'system' as const, isManuallyClosed: false } : {}),
  }),
  loadArtifacts: (newArtifacts) => set((state) => {
    const mappedArtifacts = newArtifacts.map(a => ({ ...a, id: Math.random().toString(36).substring(2, 9) }));
    const previous = state.artifacts.find((a) => a.id === state.currentArtifactId);
    const { chosen, pendingLeft } = pickSelection(mappedArtifacts, state.pendingSelection, previous);
    return {
      artifacts: mappedArtifacts,
      currentArtifactId: chosen?.id ?? null,
      pendingSelection: pendingLeft,
    };
  }),
  selectWhenLoaded: (key) => set({ pendingSelection: key }),
  setManuallyClosed: (closed) => set({ isManuallyClosed: closed }),
}));
