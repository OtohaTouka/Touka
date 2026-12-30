import { describe, expect, it } from 'vitest';
import { suggestFolder } from '../new_folder';

/** 後端收的名稱（`utils/isolation_policy.is_skill_segment` 的字）。 */
const TAKES = /^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/;

describe('suggestFolder', () => {
  it.each([
    ['MyGame', 'MyGame'],
    ['  My  Game ', 'My-Game'],
    ['a/b\\c: d?', 'abc-d'],
    ['..hidden_-x', 'hidden_-x'],
    ['- - x', 'x'],
    ['9 lives', '9-lives'],
  ])('%s → %s', (name, folder) => {
    expect(suggestFolder(name)).toBe(folder);
    expect(folder).toMatch(TAKES);
  });

  it('太長的截到 64 字', () => {
    expect(suggestFolder(`${'a'.repeat(70)} b`)).toBe('a'.repeat(64));
  });

  it.each(['', '   ', '!!!', '我的遊戲', 'Touka 重構', 'café'])('「%s」不猜', (name) => {
    expect(suggestFolder(name)).toBe('');
  });
});
