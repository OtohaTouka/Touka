import { describe, it, expect } from 'vitest';
import { clearAccessToken } from '@/lib/connections';
import {
  CODE_FOLD_MAX_LINES, CODE_FOLD_PREVIEW_LINES, MAX_REMEMBERED_EXPANDED, foldCode, rememberExpanded, wasExpanded,
} from '../codeFold';

// codeblock-collapse：超過 30 行的程式碼區塊預設只顯示前 15 行；展開過的區塊記在這個分頁的記憶體
const lines = (n: number) => Array.from({ length: n }, (_, i) => `line ${i + 1}`).join('\n');

describe('foldCode', () => {
  it('leaves a block of up to 30 lines as it is', () => {
    expect(CODE_FOLD_MAX_LINES).toBe(30);
    expect(foldCode(lines(30))).toEqual({ lineCount: 30, foldable: false, preview: lines(30) });
  });

  it('folds a block of 31 lines and more down to its first 15 lines', () => {
    expect(CODE_FOLD_PREVIEW_LINES).toBe(15);
    expect(foldCode(lines(31))).toEqual({ lineCount: 31, foldable: true, preview: lines(15) });
    expect(foldCode(lines(423))).toEqual({ lineCount: 423, foldable: true, preview: lines(15) });
  });

  it('counts an empty block as one line', () => {
    expect(foldCode('')).toEqual({ lineCount: 1, foldable: false, preview: '' });
  });
});

describe('expanded code blocks', () => {
  it('remembers a block the user expanded and forgets it once collapsed', () => {
    rememberExpanded('m1:0', true);
    expect(wasExpanded('m1:0')).toBe(true);
    expect(wasExpanded('m1:7')).toBe(false);
    rememberExpanded('m1:0', false);
    expect(wasExpanded('m1:0')).toBe(false);
  });

  it('drops the oldest block past the limit', () => {
    for (let i = 0; i <= MAX_REMEMBERED_EXPANDED; i += 1) rememberExpanded(`limit:${i}`, true);
    expect(wasExpanded('limit:0')).toBe(false);
    expect(wasExpanded('limit:1')).toBe(true);
    expect(wasExpanded(`limit:${MAX_REMEMBERED_EXPANDED}`)).toBe(true);
  });

  it('forgets every block when the account or backend changes', () => {
    rememberExpanded('scope:0', true);
    clearAccessToken();
    expect(wasExpanded('scope:0')).toBe(false);
  });
});
