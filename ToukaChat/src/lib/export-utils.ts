// src/lib/export-utils.ts
import { Session } from './types';
import { migrateFlatToTree, MessageNode } from './tree_history';
import { getSystemEpoch, toEpochMs } from './time_utils';

/**
 * 計算線性訊息序列中完整的來回數（SSOT）。
 * 定義：user + 其後緊接的 assistant = 1 round。
 * - 跳過 system/nudge 等非對話角色
 * - 末尾無 assistant 配對的 user 不計入
 */
export function countRounds(messages: readonly { role: string }[]): number {
    let rounds = 0;
    let i = 0;
    while (i < messages.length) {
        if (messages[i].role === 'user') {
            let j = i + 1;
            while (j < messages.length &&
                   messages[j].role !== 'user' && messages[j].role !== 'assistant') {
                j++;
            }
            if (j < messages.length && messages[j].role === 'assistant') {
                rounds++;
                i = j + 1;
            } else {
                i++;
            }
        } else {
            i++;
        }
    }
    return rounds;
}

/** 訊息實際時間（Open WebUI 用秒）：timestamp 秒或毫秒都認；沒有就照舊用 createdAt（毫秒）或匯出當下。 */
const messageSeconds = (msg: Pick<MessageNode, 'timestamp' | 'createdAt'> | undefined): number =>
    Math.floor((toEpochMs(msg?.timestamp) ?? (msg?.createdAt || getSystemEpoch())) / 1000);

/**
 * 將 Touka 的會話與訊息轉換成 Open WebUI 的全量匯出格式 (.json)
 */
export function formatToOpenWebUI(session: Session, selectedModel: string) {
    const tree = migrateFlatToTree(session.messages);
    const messages = Object.values(tree.messages);
    // 解除綁定的對話（ADR-0326 決定 10）用原本的對象，不是目前選的模型
    const targetModel = session.agent_id || session.home_for_agent || session.former_agent_id || selectedModel || "ToukaGroup";
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    const messageRecord: Record<string, any> = {};

    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    messages.forEach((msg: any) => {
        messageRecord[msg.id] = {
            id: msg.id,
            parentId: msg.parentId,
            childrenIds: msg.childrenIds || [],
            role: msg.role,
            content: msg.content,
            timestamp: messageSeconds(msg),
            models: [targetModel]
        };
    });

    return {
        id: session.id,
        user_id: "touka-user",
        title: session.title,
        chat: {
            id: session.id,
            title: session.title,
            models: [targetModel],
            params: {},
            history: {
                messages: messageRecord
            }
        },
        updated_at: Math.floor((session.updatedAt || getSystemEpoch()) / 1000),
        created_at: messageSeconds(messages[0])
    };
}

/** 存檔用的 blob 網址留多久才放掉：有些瀏覽器在點下去之後才開始讀（和 FileSaver.js 相同的 40 秒）。 */
const DOWNLOAD_URL_LIFETIME_MS = 40_000;

/** 把內容交給瀏覽器存檔。 */
export function saveBlob(blob: Blob, filename: string) {
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = filename;
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    setTimeout(() => URL.revokeObjectURL(url), DOWNLOAD_URL_LIFETIME_MS);
}

/**
 * 觸發瀏覽器下載 JSON 檔案
 */
// eslint-disable-next-line @typescript-eslint/no-explicit-any
export function triggerDownload(content: any, filename: string) {
    saveBlob(new Blob([JSON.stringify(content, null, 2)], { type: 'application/json' }), filename);
}
