/**
 * git 畫面的顯示規則（ADR-0341 PR 2）：不可印的字寫成跳脫碼、讀不了時的說明、檔案分組。
 */
import { describe, it, expect } from 'vitest';
import i18n from '@/lib/i18n';
import { gitFileGroups, gitStateKey, shownGitText } from '../git_display';

describe('shownGitText', () => {
  it.each([
    ['a\nb.txt', 'a\\u000ab.txt'],
    ['\u001b[31mred', '\\u001b[31mred'],
    ['evil\u202Etxt.exe', 'evil\\u202etxt.exe'],
    ['zero\u200Bwidth', 'zero\\u200bwidth'],
    ['line\u2028sep', 'line\\u2028sep'],
    ['nb\u00A0space', 'nb\\u00a0space'],
    ['lone\uD800x', 'lone\\ud800x'],
    ['private\u{F0000}', 'private\\U000f0000'],
    ['back\\slash', 'back\\\\slash'],
  ])('%j 顯示成 %j', (raw, shown) => {
    expect(shownGitText(raw)).toBe(shown);
  });

  it('一般文字、空白、中文與 emoji 照原樣', () => {
    expect(shownGitText('src/遊戲 main.js 🎮')).toBe('src/遊戲 main.js 🎮');
  });

  it('偽造的跳脫碼看得出來（反斜線變兩個）', () => {
    expect(shownGitText('\\u202e')).toBe('\\\\u202e');
  });
});

describe('gitStateKey', () => {
  it.each([
    ['no_git', null, 'git.state.no_git'],
    ['too_large', 'git_zone', 'git.state.git_zone'],
    ['too_large', 'ignore_rules', 'git.state.ignore_rules'],
    ['outside', 'gitdir_outside', 'git.state.outside'],
    ['something_new', null, 'git.state.unreadable'],
  ])('%s／%s → %s，兩種語言都有', (state, reason, key) => {
    expect(gitStateKey(state, reason)).toBe(key);
    expect(i18n.exists(key, { lng: 'zh-TW' })).toBe(true);
    expect(i18n.exists(key, { lng: 'en' })).toBe(true);
  });
});

describe('gitFileGroups', () => {
  it.each([
    ['M', '.', ['staged']],
    ['.', 'M', ['unstaged']],
    ['M', 'M', ['staged', 'unstaged']],
    ['A', 'D', ['staged', 'unstaged']],
    ['?', '?', ['untracked']],
    ['U', 'U', ['conflicts']],
    ['D', 'D', ['conflicts']],
  ])('XY %s%s → %j', (staged, worktree, groups) => {
    expect(gitFileGroups(staged, worktree)).toEqual(groups);
  });
});
