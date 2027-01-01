import type { components, operations } from '@/types/api';

export type EffortLevels = components['schemas']['EffortLevels'];
export type HeartbeatSchedule = components['schemas']['HeartbeatSchedule'];
export type ScheduleView = components['schemas']['ScheduleView'];
export type SaveResult = components['schemas']['SaveResult'];
export type SplitResult = components['schemas']['SplitSessionResponse'];
export type SessionActivity = components['schemas']['SessionActivityResponse'];
export type BackgroundCommand = components['schemas']['BackgroundCommand'];
export type BackgroundCommandsResponse = components['schemas']['BackgroundCommandsResponse'];
export type AwayPermitConfig = components['schemas']['AwayPermitConfig'];
export type AwayPermitStatus = components['schemas']['AwayPermitStatus'];
export type AwayPermitView = components['schemas']['AwayPermitView'];
export type AwayPermitOpenRequest = components['schemas']['AwayPermitOpenRequest'];
export type WaitingListResponse = components['schemas']['WaitingListResponse'];
export type EarlierMessage = components['schemas']['EarlierMessage'];
export type EarlierMessagesResponse = components['schemas']['EarlierMessagesResponse'];
export type RunningSubagentActivity = components['schemas']['RunningSubagentActivity'];
export type SubagentRunResponse = components['schemas']['SubagentRunResponse'];
export type SubagentOutputResponse = components['schemas']['SubagentOutputResponse'];
export type SessionSaveResponse = components['schemas']['SessionSaveResponse'];
export type ContinueTurnResponse = components['schemas']['ContinueTurnResponse'];
export type StreamStartedEvent = components['schemas']['StreamStartedEvent'];
export type StreamTerminalEvent = components['schemas']['StreamTerminalEvent'];
export type UiPersistence = components['schemas']['UiPersistence'];
export type SessionSnapshot = components['schemas']['PresentSessionSnapshot'] | components['schemas']['AbsentSessionSnapshot'];
export type BufferedStreamState = components['schemas']['BufferedStreamState'];
export type Interjection = components['schemas']['Interjection'];
// 「我還在」的回應（ADR-0366）
export type PresenceTouchResponse = components['schemas']['PresenceTouchResponse'];
export type ReviewerRulesView = components['schemas']['ReviewerRulesView'];
export type ReviewerRulesImport = components['schemas']['ReviewerRulesImport'];
export type ReviewGrantView = components['schemas']['ReviewGrantView'];
export type ReviewGrantList = components['schemas']['ReviewGrantList'];
export type GitCommitView = components['schemas']['GitCommitView'];
export type GitHeadView = components['schemas']['GitHeadView'];
export type GitStatusView = components['schemas']['GitStatusView'];
export type GitFileView = components['schemas']['GitFileView'];
export type GitDiffView = components['schemas']['GitDiffView'];
// 任務清單（ADR-0343）：串流事件的精簡版、讀取入口的完整版
export type TaskListSummary = components['schemas']['TaskListSummary'];
export type TaskListView = components['schemas']['TaskListView'];
export type TaskListResponse = components['schemas']['TaskListResponse'];
export type TaskListEvent = components['schemas']['TaskListEvent'];
export type ModelLifecycleAlert = components['schemas']['ModelLifecycleAlert'];
export type RestoreStatus = components['schemas']['RestoreStatus'];
export type AgentResetRequest = components['schemas']['AgentResetRequest'];
export type AgentResetResponse = components['schemas']['AgentResetResponse'];
export type LastResetStatus = components['schemas']['LastResetStatus'];
export type MemoryScrubReport = components['schemas']['MemoryScrubReport'];
export type ScrubItemResult = components['schemas']['ScrubItemResult'];

// ADR-0312：本機小幫手設定頁
export type LocalHelperStatus = components['schemas']['LocalHelperStatus'];
export type LocalPairingCreated = components['schemas']['LocalPairingCreated'];
export type LocalOpenRequest = components['schemas']['LocalOpenRequest'];
export type LocalOpenResult = components['schemas']['LocalOpenResult'];
export type LocalFolderPage = components['schemas']['LocalFolderPage'];
export type LocalFolderView = components['schemas']['LocalFolderView'];
export type LocalFolderRemembered = components['schemas']['LocalFolderRemembered'];
export type LocalSoulChoice = components['schemas']['LocalSoulChoice'];
export type LocalWorkspaceWish = components['schemas']['LocalWorkspaceWish'];
export type LocalWorkspaceProgress = components['schemas']['LocalWorkspaceProgress'];
export type LocalFolderSoulsRequest = components['schemas']['LocalFolderSoulsRequest'];
export type LocalFolderSoulsResult = components['schemas']['LocalFolderSoulsResult'];
export type LocalRevokeRequest = components['schemas']['LocalRevokeRequest'];
export type LocalRevokeResult = components['schemas']['LocalRevokeResult'];
export type LocalLeaseStatus = components['schemas']['LocalLeaseStatus'];
export type LocalLeaseEndRequest = components['schemas']['LocalLeaseEndRequest'];
export type LocalLeaseEndResult = components['schemas']['LocalLeaseEndResult'];
export type LocalRunList = components['schemas']['LocalRunList'];
export type LocalRunView = components['schemas']['LocalRunView'];
export type LocalRunEndedView = components['schemas']['LocalRunEndedView'];
export type LocalRunStopRequest = components['schemas']['LocalRunStopRequest'];
export type LocalRunStopResult = components['schemas']['LocalRunStopResult'];

// ADR-0335：開發者通道設定頁
export type DevChannelStatus = components['schemas']['DevChannelStatus'];
export type DevChannelHistory = components['schemas']['DevChannelHistory'];
export type DevCredentialCreated = components['schemas']['DevCredentialCreated'];
export type DevReport = components['schemas']['DevReport'];
export type DevAnnouncement = components['schemas']['Announcement'];

// ADR-0292：Hook 設定頁
export type HooksConfig = components['schemas']['HooksConfig-Input'];
export type HookMatcherGroup = components['schemas']['HookMatcherGroup'];
export type CommandHook = components['schemas']['CommandHook'];
export type HttpHook = components['schemas']['HttpHook'];
export type HookHandler = CommandHook | HttpHook;
export type HookHealth = components['schemas']['HookHealthOut'];
export type HookRun = components['schemas']['HookRunOut'];
export type HooksConfigResponse = components['schemas']['HooksConfigResponse'];

export type SoulUpdateInput = components['schemas']['SoulUpdateRequest'];
export type SoulUpdateResult = operations['update_soul_v1_souls__soul_id__post']['responses'][200]['content']['application/json'];

export type BackendProtocol = 'openai' | 'anthropic';

export interface VSCodeBridge {
    postMessage(message: Record<string, unknown>): void;
}

export interface Connection {
    id: string;
    name: string;
    url: string;
    apiKey: string;
    provider: string;
    protocol: string;
    enabled?: boolean;
    /** P5-#4：請求逾時（毫秒）；未設或 0＝不限。僅套用於一般請求（fetchTouka），不影響聊天串流。 */
    requestTimeoutMs?: number;
}

export interface Model {
    id: string;
    object: string;
    owned_by: string;
    name?: string;
    is_agent?: boolean;
}

export interface Tool {
    name: string;
    description: string;
    inputSchema?: Record<string, unknown>;
    category?: string;
}

export interface McpServerStatus {
    name: string;
    generation?: number;
    isolation?: Pick<McpIsolationView, 'class' | 'origin' | 'record_state'> & {
        state: 'running' | 'not_started' | 'waiting_isolation' | 'waiting_probe' | 'suspended';
        level: components['schemas']['IsolationStatusResponse']['level'];
        features: string[];
        reason: string | null;
        manual_start?: {
            fallback: NonNullable<McpRestartRequest['isolation_ack']>;
            features: string[];
            generation: number;
            bound: string;
        };
    } | null;
    status: 'connected' | 'error' | 'disconnected' | 'not_started' | 'circuit_open';
    tools_count: number;
    url: string;
    // 健康管理：最後脫敏錯誤、斷路器狀態、重啟次數（供 MCP 分頁狀態徽章/診斷顯示）。
    last_error?: string | null;
    last_error_at?: number | null;
    circuit_state?: 'CLOSED' | 'OPEN' | 'HALF_OPEN' | null;
    restart_count?: number;
    cache?: {
        enabled: boolean;
        entries: number;
        public_entries: number;
        private_entries: number;
        hits: number;
        misses: number;
        writes: number;
        evictions: number;
        max_entries: number;
    };
    subscription?: {
        enabled: boolean;
        status: 'disabled' | 'not_started' | 'listening' | 'stale';
        stale: boolean;
        reconnect_attempts: number;
        handle_count: number;
    };
}

export type McpHubServer = components["schemas"]["MCPHubServerItem"];
export type ConnectionsSaved = components["schemas"]["ConnectionsSaved"];
export type McpConfigSaveResponse = components["schemas"]["McpConfigSaveResponse"];
export type InvalidMcpServer = components["schemas"]["InvalidMcpServer"];
export type McpIsolationView = components["schemas"]["McpIsolationView"];
export type McpRestartRequest = components["schemas"]["McpRestartRequest"];
export type McpIsolationUpdateRequest = components["schemas"]["McpIsolationUpdateRequest"];
export type SandboxPathGrant = components["schemas"]["SandboxPathGrant"];
// The API returns the sanitised UserOut projection everywhere (admin endpoints,
// /auth/me, /auth/register) — never the internal User with password hash / refresh JTIs.
export type User = components["schemas"]["UserOut"];
export type UserCreate = components["schemas"]["UserCreate"];
// 兩個登出端點的回應：revoked 說有沒有真的登出（ADR-0334 修訂、ADR-0336）
export type LogoutResult = components["schemas"]["LogoutResult"];
// 靈魂的形象來源（ADR-0351）
export type AvatarManifest = components["schemas"]["AvatarManifest"];
export type AvatarImageInfo = components["schemas"]["AvatarImageInfo"];
/** 形象圖片端點回的類型（ADR-0351）。 */
export type AvatarImageMediaType = keyof operations["get_avatar_image_v1_ui_avatar_image_get"]["responses"][200]["content"];

export interface Skill {
    id: string;
    name: string;
    description: string;
    system_prompt: string;
    required_tools: string[];
    mcp_servers: string[];
    is_system?: boolean;
    // ADR-0074 版本追蹤：catalog 安裝來源 provenance（自建/URL 安裝為 null/缺）。
    source_catalog_id?: string | null;
    source_commit?: string | null;
}

export interface CustomModel {
    id: string;
    name: string;
    description: string;
    systemPrompt: string;
    baseModel: string;
    temperature: number;
    topP: number;
    topK: number;
    enabledTools: string[];
    safetyMode?: "off" | "balanced" | "strict";
    safetySettings?: Array<{ category: string; threshold: string }>;
}

export interface Session {
    /** 同 scope/server generation 的內容版本；不是授權憑證。 */
    revision?: string;
    id: string;
    title: string;
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    messages: any; // 支援平鋪 [unknown[]] 或 樹狀 [TreeHistory] 格式
    updatedAt: number;
    is_home?: boolean;
    home_for_agent?: string | null;
    /** 舊家（ADR-0306）：後端由交接紀錄推導，只在對話清單有。只能看、不能再聊。 */
    is_old_home?: boolean;
    agent_id?: string | null;
    /** 解除綁定時綁的是誰（ADR-0326 決定 10）：原本的代理人刪掉或名字給了新代理人；只能看，存檔不收。 */
    former_agent_id?: string | null;
    project_id?: string | null;
    auth_level?: string;
    active_mcp_servers?: string[];
    active_skills?: string[];
    round_count?: number;
    context_summary?: string | null;
    /** HAX G17（ADR-0086）：無痕對話——只存記憶體，不持久化、不匯出。 */
    incognito?: boolean;
    /** ADR-0087：深入研究模式——本 session 的對話走多步搜尋＋引用報告。 */
    deepResearch?: boolean;
    // ADR-0161：MCP 動態掛載模式旗標（逐則、記憶體內、切走歸零，同 deepResearch 語意）。
    mcpDispatcher?: boolean;
}

export type ProjectFolder = components["schemas"]["ProjectFolder"];
export type ProjectPlaceView = components["schemas"]["ProjectPlaceView"];
export type ProjectPlaceWish = components["schemas"]["ProjectPlaceWish"];
export type WorkspaceView = components["schemas"]["WorkspaceView"];
export type NewFolderState = components["schemas"]["NewFolderState"];
export type NewFolderProject = components["schemas"]["NewFolderProject"];

export interface Project {
    id: string;
    name: string;
    root_path: string;
    description: string;
    updatedAt: number;
    /** 資料夾在專案主人的電腦上（ADR-0378）；Touka 看不出來時沒有這一欄。 */
    on_computer?: boolean;
    /** 只有 `on_computer` 時有。 */
    owned_by?: 'you' | 'someone_else' | 'nobody';
    /** 只有自己的才有：空的是要重新選；沒有這一欄是現在讀不到。 */
    computer_folders?: ProjectFolder[];
}

export type AutonomyConfig = components["schemas"]["AutonomyConfigModel-Input"];
export type ReviewerModelOption = components["schemas"]["ReviewerModelOption"];
export type SlidingWindowConfig = components["schemas"]["SlidingWindowConfig"];

export interface PermissionConfig {
    roles: Record<string, {
        desc?: string;
        allowed_tools: string[];
        denied_tools: string[];
        allowed_mcp_servers: string[];
        allowed_skills: string[];
        /**
         * MCP 工具面拒絕清單（ADR-0195 軸 B），形如 `server/tool` 或 `server/*`。
         * 選填：既有 permissions.json 無此欄位，設為必填會讓載入的舊設定型別不合。
         */
        denied_mcp_tools?: string[];
    }>;
    agent_mappings: Record<string, string>;
    mcp_servers?: string[];
    system_config: {
        default_role: string;
        allow_unregistered_agents: boolean;
    };
}

export interface IdentityMap {
    tag_rules: Record<string, {
        role: string;
        capabilities: string[];
    }>;
    agent_overrides: Record<string, {
        role: string;
        capabilities: string[];
    }>;
    default_role: string;
}

export interface AgentIdentity {
    id: string;
    name: string;
    type: string;
    is_group: boolean;
    aliases?: string[];
    // tag_rules-aware 有效角色／能力（後端 get_all_agents 附；ADR-0158 後續）：
    // 無 override 的 agent 顯示這裡的真實角色（是靈魂即 Owner），不再一律 default_role。
    effective_role?: string;
    effective_capabilities?: string[];
    has_override?: boolean;
}


export interface AskUserQuestion {
    question: string;
    options: string[];
    multiSelect?: boolean;
    allowOther?: boolean;
    header?: string;
}

/** HAX G10（ADR-0085）：ask_user 工具的提問請求（經 SSE ask_user_request 事件抵達前端）。 */
export interface AskUserRequest {
    id: string; // ask_user token
    questions: AskUserQuestion[];
}

export interface SkillInstallRequest {
    id: string; // 審核 ID (exec_id)
    skill_id: string;
    name: string;
    description: string;
    command: string;
    // 演化部署（skill_creation_approval_request，is_creation=true）僅帶 source_code 與 dependencies，
    // 不含 args／permissions／env_requirements（launch command 於核准後才組出）——故三者
    // 對安裝事件必填、對部署事件為選填。
    args?: string[];
    permissions?: string[];
    env_requirements?: string[];
    source_code?: string;
    dependencies?: string; // 部署時要裝的套件清單全文；空字串＝沒有
    is_creation?: boolean;
}

// ADR-0074：策展真技能的單一檔案（相對路徑 ＋ 釘 sha256，安裝時逐檔內容驗證）。
export interface CatalogFile {
    path: string;
    sha256: string;
}

// ADR-0074：真技能策展目錄一筆（能力型 .skill，含可執行腳本；釘 commit 從 raw 抓取安裝）。
export interface CatalogSkill {
    id: string;
    name: string;
    category: string;
    description: string;
    repo: string;
    commit: string;
    base_path: string;
    files: CatalogFile[];
    author: string;
    license: string;
}

// ADR-0355：核准卡統計與卡上的審查員分類碼（後端 review_codes 的封閉集合）
export type ApprovalStatsResponse = components['schemas']['ApprovalStatsResponse'];
export type ReviewCode = components['schemas']['ReviewCodeCount']['code'];
export type CardOutcome = components['schemas']['CardOutcomeCount']['code'];
export type CardReason = components['schemas']['CardReasonCount']['code'];
export type CardSurface = components['schemas']['CardSurfaceCount']['code'];
export type ReviewVerdict = components['schemas']['ReviewVerdictCount']['code'];
export type GrantCode = components['schemas']['GrantCodeCount']['code'];
export type HumanOnlyDetail = components['schemas']['HumanOnlyDetailCount']['code'];
export type BlockCode = components['schemas']['BlockCodeCount']['code'];
export type AutoAllowCode = components['schemas']['AutoAllowCodeCount']['code'];
export type ClosedTalks = components['schemas']['ClosedTalksResponse'];
export type OpenedTalks = components['schemas']['OpenTalksResponse'];
export type SoulCopyView = components['schemas']['SoulCopyView'];
export type SoulNotes = components['schemas']['SoulNotes'];
export type SoulNote = components['schemas']['SoulNote'];
export type SoulNotePart = components['schemas']['NotePart'];
export type SoulNoteAction = components['schemas']['SoulNoteAction'];
/** 刪對話的結果；`half`：選了連靈魂那份也刪，不知道停在哪，它那份可能已經少了一部分；
 * `changed`：這一頁還沒讀到的內容裡有人說的話，或按下去的同時對話又有新內容；再按一次就好。 */
export type DeleteOutcome = boolean | 'half' | 'changed';
export type NotCountedSurface = ApprovalStatsResponse['not_counted'][number];
