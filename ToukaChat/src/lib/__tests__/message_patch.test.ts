import { describe, expect, it } from 'vitest';
import golden from './messagePatch.golden.json';
import { diffTree } from '../message_patch';
import type { TreeHistory } from '../tree_history';

describe('對話樹變了哪些（和後端共用案例檔，ADR-0387）', () => {
  it.each(golden.cases.map(c => [c.name, c] as const))('%s', (_name, c) => {
    const [base, next] = [c.base, c.next] as unknown as TreeHistory[];
    expect(diffTree(base, next)).toEqual(c.patch);
  });
});
