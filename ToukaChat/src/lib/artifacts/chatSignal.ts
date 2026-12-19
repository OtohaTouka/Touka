/**
 * 送進成品框的對話狀態（ADR-0348）：待機、在想、在回覆，加上畫面上最後一則已經結束的回覆的表情。純函式。
 *
 * 照畫面上的那條路（`getLinearMessages`）算，和成品清單、聊天畫面一致。送出中最後一則是正在串流的
 * 回覆：狀態看它有沒有正文（只有思考算在想），表情跳過它往前取。
 */
import { CHAT_EMOTIONS, readEmotionTag, type ChatEmotion } from './emotionTag';
import type { MessageNode } from '@/lib/tree_history';

export const CHAT_SIGNAL_STATES = ['idle', 'thinking', 'replying'] as const;
export type ChatSignalState = (typeof CHAT_SIGNAL_STATES)[number];

export interface ChatSignal {
  state: ChatSignalState;
  emotion: ChatEmotion;
}

/** 頁面送進框的訊息標記（框裡的 `window.toukaChat` 只認這個）。 */
export const CHAT_SIGNAL_CHANNEL = 'touka-chat-signal';

export const IDLE_SIGNAL: ChatSignal = { state: 'idle', emotion: CHAT_EMOTIONS[0] };

export function chatSignalOf(linear: readonly MessageNode[], isSending: boolean): ChatSignal {
  const last = linear.at(-1);
  const streaming = isSending && last?.role === 'assistant' ? last : undefined;
  // 內容不一定是字串（匯入的舊資料、後端的 None），當成沒有字
  const text: unknown = streaming?.content;
  const state: ChatSignalState = !isSending ? 'idle' : typeof text === 'string' && text.trim() ? 'replying' : 'thinking';
  for (let i = linear.length - 1; i >= 0; i -= 1) {
    const message = linear[i];
    if (message === streaming || message.role !== 'assistant') continue;
    return { state, emotion: readEmotionTag(message.content) ?? IDLE_SIGNAL.emotion };
  }
  return { state, emotion: IDLE_SIGNAL.emotion };
}

export function buildChatSignalMessage(nonce: string, signal: ChatSignal) {
  return { channel: CHAT_SIGNAL_CHANNEL, nonce, type: 'state', state: signal.state, emotion: signal.emotion };
}
