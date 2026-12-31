import { useCallback, useState } from 'react';
import { fetchTouka, getActiveProxyUrl } from '@/lib/connections';
import type { ErrorCode } from '@/lib/error_codes';
import { getResponseErrorCode, logSSOTError } from '@/lib/error_handler';
import { isUnderWay } from '@/lib/local_workspace';
import type { LocalFolderView, LocalSoulChoice, LocalWorkspaceProgress, LocalWorkspaceWish } from '@/lib/types';
import { LOCAL_BRIDGE_TIMEOUT_MS } from './useLocalBridgeRead';
import type { LocalHelperFolders } from './useLocalHelperFolders';

const WORKSPACES_PATH = '/v1/local-bridge/workspaces';

/** 沒有送出的原因；只有 `failed` 是不確定有沒有送出。 */
export type WorkspaceRefusal =
    | { kind: 'not_done'; code: string | null }
    | { kind: 'refused'; code: ErrorCode | null }
    | { kind: 'invalid' }
    | { kind: 'failed' };

/** 要給人看的那一件。`mine`：這一頁送的；`program`：名單上的它現在可以跑程式。 */
export interface ShownWorkspace extends LocalWorkspaceProgress {
    mine: boolean;
    program: boolean;
}

export interface LocalWorkspaces {
    /** 小幫手收不收（0.19.0 起）；離線時是上次看到的，沒看過是 `null`。 */
    available: boolean | null;
    /** 會不會照設定建資料夾、順便開租約（0.20.0 起，ADR-0398）；離線時是上次看到的。 */
    creates: boolean;
    /** 新資料夾可以放的位置：已開放資料夾的旁邊。只是建議，能不能放由小幫手說。 */
    places: string[];
    /** 現在不能送的原因。 */
    blocked: 'offline' | 'busy' | null;
    /** Touka 現在記得的那一件，不一定是這一頁送的。 */
    progress: ShownWorkspace | null;
    /** 這一頁送的那一件；別的分頁又送了別的，也還在。 */
    own: ShownWorkspace | null;
    /** 有哪些靈魂；這一次沒讀到就是上次的。 */
    choices: LocalSoulChoice[];
    sending: boolean;
    /** `null` 是送出去了，之後看 `progress`。 */
    send: (wish: LocalWorkspaceWish) => Promise<WorkspaceRefusal | null>;
}

const PLACES_SHOWN = 3;

/** 每個資料夾的上一層，跑程式的排前面。使用者資料夾底下的不列：小幫手不收。 */
function placesNear(folders: LocalFolderView[]): string[] {
    const found = new Map<string, string>();
    for (const { path } of [...folders].sort((a, b) => Number(b.executable) - Number(a.executable))) {
        const parent = path.replaceAll('/', '\\').split('\\').slice(0, -1).join('\\');
        const place = parent.endsWith(':') ? `${parent}\\` : parent;
        const key = place.toLowerCase();
        if (place && !/^[a-z]:\\users(\\|$)/.test(key) && !found.has(key)) found.set(key, place);
    }
    return [...found.values()].slice(0, PLACES_SHOWN);
}

async function refusalFrom(res: Response): Promise<WorkspaceRefusal> {
    if (res.status === 422) return { kind: 'invalid' };
    const code = await getResponseErrorCode(res);
    if (code && code !== 'SYSTEM_ERROR') return { kind: 'refused', code };
    return res.status === 403 || res.status === 409 ? { kind: 'refused', code: null } : { kind: 'failed' };
}

async function ask(wish: LocalWorkspaceWish): Promise<LocalWorkspaceProgress | WorkspaceRefusal> {
    try {
        const res = await fetchTouka(getActiveProxyUrl(), WORKSPACES_PATH, {
            method: 'POST',
            body: JSON.stringify(wish),
            signal: AbortSignal.timeout(LOCAL_BRIDGE_TIMEOUT_MS),
        });
        if (!res.ok) return await refusalFrom(res);
        const progress = (await res.json()) as LocalWorkspaceProgress;
        return progress.state === 'not_done' ? { kind: 'not_done', code: progress.code ?? null } : progress;
    } catch (err) {
        logSSOTError(err, 'useLocalWorkspace');
        return { kind: 'failed' };
    }
}

/** 這一頁送出的那一件：最後看到的樣子，和記下時手上的那一份名單（還沒記是 `undefined`）。 */
interface Sent {
    last: LocalWorkspaceProgress;
    /** 送的時候勾了誰。 */
    ticked: string[];
    before?: LocalHelperFolders | null;
    /** Touka 那裡已經沒有它了；之後讀不到，也不退回之前的說法。 */
    gone?: boolean;
}

/** 這一頁送的現在怎樣；還看得到它的時候，`last` 就是那一頁說的。 */
function whereItIs({ last }: Sent, gone: boolean): LocalWorkspaceProgress {
    // Touka 重開、換了配對或又收了別件，就忘了它；小幫手的視窗可能還開著：不能說沒有做
    return gone && isUnderWay(last) ? { ...last, state: 'unsure', code: null, lease: last.lease && 'unsure' } : last;
}

/**
 * 從 Touka 新增、放寬工作區（ADR-0384）。Touka 登記好就回，做到哪裡看 `folders`（這一頁本來就在讀的）；
 * `onSent` 要馬上重讀它：那會丟掉還在路上的舊回應，所以之後換的每一份都是送出之後才問的。
 */
export function useLocalWorkspace(folders: LocalHelperFolders | null, onSent: () => void): LocalWorkspaces {
    const [sending, setSending] = useState(false);
    const [sent, setSent] = useState<Sent | null>(null);
    const [seen, setSeen] = useState<Pick<LocalWorkspaces, 'available' | 'creates' | 'choices'>>({ available: null, creates: false, choices: [] });

    const read = folders?.kind === 'loaded' ? folders.data : null;
    const page = read?.workspace ?? null;
    const mine = sent !== null && page?.ticket === sent.last.ticket;
    const unpaired = folders?.kind === 'denied' || (folders?.kind === 'failed' && folders.code === 'LOCAL_HELPER_NOT_PAIRED');
    const fresh = (read !== null || unpaired) && sent?.before !== undefined && folders !== sent.before;
    const gone = sent !== null && !mine && (!!sent.gone || fresh);
    // 沒存成的靈魂，後來選好了沒有。Touka 忘了這一件不一定是人重選了（重開、過期、又收了別件也會），要看名單：
    // 勾的都在了；或有沒勾過的（送出前就先拿掉了，會有就是後來選的）
    const souls = read?.folders?.find((folder) => folder.id === sent?.last.id)?.souls ?? [];
    const chosen = gone && sent.last.souls_saved === false
        && (sent.ticked.every((soul) => souls.includes(soul)) || souls.some((soul) => !sent.ticked.includes(soul)));
    if (sent && sent.before === undefined) setSent({ ...sent, before: folders });
    else if (sent && mine && page !== sent.last) setSent({ ...sent, last: page, gone: false });
    else if (sent && chosen) setSent({ ...sent, last: { ...sent.last, souls_saved: null } });
    else if (sent && gone && !sent.gone) setSent({ ...sent, gone });

    const available = folders?.kind === 'denied' ? null : read?.sets_workspaces ?? seen.available;
    // 連著卻沒有這一格：Touka 換回舊版了，不能照上次的
    const connected = read?.sets_workspaces != null;
    const creates = folders?.kind !== 'denied' && (connected ? read.creates_folders === true : seen.creates);
    const choices = read?.choices ?? seen.choices;
    if (available !== seen.available || creates !== seen.creates || choices !== seen.choices) setSeen({ available, creates, choices });

    const ours = sent && whereItIs(sent, gone);
    // 別件；或沒有別件了、自己的也有過結論：不再說
    const shown = gone && (page || !isUnderWay(sent.last)) ? page : ours ?? page;
    const show = (one: LocalWorkspaceProgress | null): ShownWorkspace | null => one && {
        ...one,
        mine: one.ticket === sent?.last.ticket,
        program: read?.folders?.some((folder) => folder.id === one.id && folder.executable) ?? false,
    };
    const offline = read !== null && read.sets_workspaces == null;

    const send = useCallback(async (wish: LocalWorkspaceWish) => {
        setSending(true);
        const answer = await ask(wish);
        setSending(false);
        if (!('kind' in answer)) setSent({ last: answer, ticked: wish.souls });
        onSent(); // 沒收到回覆的也可能已經登記了
        return 'kind' in answer ? answer : null;
    }, [onSent]);

    return {
        available,
        creates,
        places: placesNear(read?.folders ?? []),
        choices,
        blocked: offline ? 'offline' : shown && isUnderWay(shown) ? 'busy' : null,
        progress: show(shown),
        own: show(ours),
        sending,
        send,
    };
}
