/**
 * 回覆裡的情緒標籤（ADR-0348）：例如結尾的【開心】。只認六個表情，中文名或英文別名（不分大小寫）；
 * 程式碼區塊、行內程式碼、`<touka_artifact>` 裡的不算；有好幾個取最後一個。純函式。
 *
 * 標籤名稱是給靈魂照寫的資料格式，不是畫面字串；畫面上的表情名稱走翻譯（`chat.emotion_marker.*`）。
 */

export const CHAT_EMOTIONS = ['neutral', 'happy', 'shy', 'angry', 'sad', 'surprised'] as const;
export type ChatEmotion = (typeof CHAT_EMOTIONS)[number];

const TAG_NAMES: ReadonlyMap<string, ChatEmotion> = new Map<string, ChatEmotion>([
  ['平常', 'neutral'], ['開心', 'happy'], ['害羞', 'shy'], ['生氣', 'angry'], ['難過', 'sad'], ['驚訝', 'surprised'],
  ...CHAT_EMOTIONS.map((id) => [id, id] as [string, ChatEmotion]),
]);

const ARTIFACT_MARKUP = /<touka_artifact\b[\s\S]*?<\/touka_artifact>/gi;
const FENCED = /(```|~~~)[\s\S]*?\1/g;
const INLINE_CODE = /`[^`\n]*`/g;
const TAG = /【([^【】\n]{1,12})】/g;

/** 內容不是字串（匯入的舊資料、後端的 None）當成沒有標籤。 */
export function readEmotionTag(text: unknown): ChatEmotion | null {
  if (typeof text !== 'string') return null;
  const prose = text.replace(ARTIFACT_MARKUP, ' ').replace(FENCED, ' ').replace(INLINE_CODE, ' ');
  let found: ChatEmotion | null = null;
  for (const match of prose.matchAll(TAG)) {
    found = TAG_NAMES.get(match[1].trim().toLowerCase()) ?? found;
  }
  return found;
}
