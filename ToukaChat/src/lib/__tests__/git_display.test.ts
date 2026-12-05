/**
 * git 畫面的顯示規則（ADR-0341 PR 2）：不可印的字寫成跳脫碼、讀不了時的說明、檔案分組。
 */
import { describe, it, expect } from 'vitest';
import i18n from '@/lib/i18n';
import {
  gitFileGroups, gitPushUnknown, gitStateKey, shownDiffLine, shownGitName, shownGitText,
} from '../git_display';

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

const ch = (code: number) => String.fromCodePoint(code);

describe('名稱與文字', () => {
  it.each([0x034f, 0x180b, 0xfe00, 0xe0100, 0x2800, 0x3164])('預設可忽略的字與點字空白 U+%s 兩種都跳脫', (code) => {
    expect(shownGitName(`x${ch(code)}y`)).toMatch(/^x\\[uU]/);
    expect(shownGitText(`x${ch(code)}y`)).toMatch(/^x\\[uU]/);
  });

  it('文字留下 tab、全形空白與表情符號的選擇符；名稱連它們也跳脫', () => {
    const keeps = `\t${ch(0x3000)}${ch(0xfe0f)}`;
    expect(shownGitText(`a${keeps}b`)).toBe(`a${keeps}b`);
    expect(shownGitName(`main${ch(0xfe0f)}`)).toBe('main\\ufe0f');
    expect(shownGitName('a\tb')).toBe('a\\u0009b');
  });

  it('diff 的行：行尾一個 CR 不顯示，中間的照樣跳脫', () => {
    expect(shownDiffLine('+a\r')).toBe('+a');
    expect(shownDiffLine('+a\rb\r')).toBe('+a\\u000db');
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

describe('gitPushUnknown', () => {
  it('沒有 git 以外的讀不了狀態都看不出不帶參數的 push 會推到哪裡', () => {
    expect(gitPushUnknown('ok')).toBe(false);
    expect(gitPushUnknown('no_git')).toBe(false);
    for (const state of ['unsupported', 'outside', 'too_large', 'timeout', 'other']) {
      expect(gitPushUnknown(state)).toBe(true);
    }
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
