/**
 * ADR-0339：預覽結果只放記憶體，下一次送訊息時只附它前面那一則 assistant 回覆的結果。
 */
import { describe, it, expect, beforeEach } from 'vitest';
import type { TreeHistory } from '@/lib/tree_history';
import { clearRenderChecks, recordRenderCheck, renderChecksBefore } from '../renderCheckResults';
import type { ArtifactRenderReport } from '../renderCheck';

function tree(reply: Record<string, unknown> = {}): TreeHistory {
  return {
    messages: {
      u1: { id: 'u1', parentId: null, role: 'user', content: 'q', childrenIds: ['a1'], timestamp: 1 },
      a1: { id: 'a1', parentId: 'u1', role: 'assistant', content: 'r', childrenIds: ['u2'], timestamp: 2, ...reply },
      u2: { id: 'u2', parentId: 'a1', role: 'user', content: 'next', childrenIds: [], timestamp: 3 },
    },
    currentId: 'u2',
  } as TreeHistory;
}

const TURN = { group: false, incognito: false };
const report = (title: string, extra: Partial<ArtifactRenderReport> = {}): ArtifactRenderReport =>
  ({ kind: 'web', title, status: 'error', problems: ['boom'], ...extra });

beforeEach(() => clearRenderChecks());

describe('renderChecksBefore', () => {
  it('附上一則回覆的結果，照記下的順序', () => {
    recordRenderCheck('a1', '<p>1</p>', report('one'));
    recordRenderCheck('a1', '<p>2</p>', report('two', { status: 'ok', problems: [] }));
    recordRenderCheck('other', '<p>3</p>', report('elsewhere'));
    expect(renderChecksBefore(tree(), 'u2', TURN)).toEqual({
      items: [report('one'), report('two', { status: 'ok', problems: [] })],
      more: 0,
    });
  });

  it('同一個成品再看一次就覆蓋；內容不同算不同成品', () => {
    recordRenderCheck('a1', '<p>1</p>', report('one'));
    recordRenderCheck('a1', '<p>1</p>', report('one', { status: 'ok', problems: [] }));
    recordRenderCheck('a1', '<p>1 改</p>', report('one'));
    expect(renderChecksBefore(tree(), 'u2', TURN)?.items.map((i) => i.status)).toEqual(['ok', 'error']);
  });

  it.each([
    ['被停止的回覆', { generationStopped: true }],
    ['出錯的回覆', { generationFailed: true }],
    ['前面不是 assistant', { role: 'user' }],
  ])('%s不附', (_name, reply) => {
    recordRenderCheck('a1', '<p>1</p>', report('one'));
    expect(renderChecksBefore(tree(reply), 'u2', TURN)).toBeUndefined();
  });

  it('沒有結果、或新訊息是第一則時不附', () => {
    expect(renderChecksBefore(tree(), 'u2', TURN)).toBeUndefined();
    recordRenderCheck('a1', '<p>1</p>', report('one'));
    expect(renderChecksBefore(tree(), 'u1', TURN)).toBeUndefined();
  });

  it.each([
    ['群聊', { group: true, incognito: false }],
    ['無痕', { group: false, incognito: true }],
  ])('%s不附', (_name, turn) => {
    recordRenderCheck('a1', '<p>1</p>', report('one'));
    expect(renderChecksBefore(tree(), 'u2', turn)).toBeUndefined();
  });

  it('換帳號、換後端時清掉', () => {
    recordRenderCheck('a1', '<p>1</p>', report('one'));
    clearRenderChecks();
    expect(renderChecksBefore(tree(), 'u2', TURN)).toBeUndefined();
  });
});
