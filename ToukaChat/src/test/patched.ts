import type { MessagePatch } from '@/lib/message_patch';
import type { MessageNode, TreeHistory } from '@/lib/tree_history';

/** 假伺服器收到一次保存：只送有變的（ADR-0387）就接到 `stored` 上，照後端 `utils/message_patch.py`；整棵送來的原樣。 */
export function patched<T extends { messages?: unknown }>(stored: unknown, body: T): T {
  const { message_patch: patch, ...rest } = body as T & { message_patch?: MessagePatch };
  if (!patch) return body;
  const tree = stored as TreeHistory;
  const messages = { ...tree.messages };
  for (const id of patch.removed ?? []) delete messages[id];
  for (const [id, links] of Object.entries(patch.links ?? {})) messages[id] = { ...messages[id], ...links };
  Object.assign(messages, patch.put as unknown as Record<string, MessageNode>);
  return { ...rest, messages: { ...tree, messages, currentId: patch.currentId } } as unknown as T;
}
