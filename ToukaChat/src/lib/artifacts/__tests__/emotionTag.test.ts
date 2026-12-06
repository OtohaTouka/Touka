/**
 * ADR-0348：回覆裡的情緒標籤。只認六個（中文名或英文別名），程式碼與成品標記裡的不算，取最後一個。
 */
import { describe, it, expect } from 'vitest';
import { CHAT_EMOTIONS, readEmotionTag } from '../emotionTag';

describe('readEmotionTag', () => {
  it('六個中文名與英文別名（不分大小寫）都對到同樣六個表情', () => {
    expect(CHAT_EMOTIONS).toEqual(['neutral', 'happy', 'shy', 'angry', 'sad', 'surprised']);
    const zh = ['平常', '開心', '害羞', '生氣', '難過', '驚訝'];
    zh.forEach((name, i) => expect(readEmotionTag(`好的。【${name}】`)).toBe(CHAT_EMOTIONS[i]));
    expect(readEmotionTag('ok【Happy】')).toBe('happy');
    expect(readEmotionTag('ok【 SURPRISED 】')).toBe('surprised');
  });

  it('有好幾個取最後一個；名單外的、物件原型上的名字都不理', () => {
    expect(readEmotionTag('【開心】先笑，後來【難過】')).toBe('sad');
    expect(readEmotionTag('【開心】結尾是【注意】')).toBe('happy');
    expect(readEmotionTag('【constructor】【toString】')).toBeNull();
    expect(readEmotionTag('沒有標籤')).toBeNull();
    expect(readEmotionTag(null)).toBeNull();
    expect(readEmotionTag(undefined)).toBeNull();
  });

  it('程式碼區塊、行內程式碼、成品標記裡的不算', () => {
    expect(readEmotionTag('【開心】\n```js\n// 【生氣】\n```')).toBe('happy');
    expect(readEmotionTag('【開心】\n~~~\n【生氣】\n~~~')).toBe('happy');
    expect(readEmotionTag('【開心】 `【生氣】`')).toBe('happy');
    expect(readEmotionTag('【害羞】<touka_artifact title="x">【生氣】</touka_artifact>')).toBe('shy');
  });
});
