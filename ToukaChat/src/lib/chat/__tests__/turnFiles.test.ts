/**
 * ADR-0341 PR 3：回合卡片的事件。形狀和後端 stored_turn_files 一樣驗；串流來的存進節點；
 * 過得了 SSE 事件白名單；組歷史時不送給模型。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fetchChatStream } from '@/lib/connections';
import { applyEventToTree } from '@/lib/stream_tree';
import type { TreeHistory } from '@/lib/tree_history';
import { buildApiHistory } from '../buildApiMessage';
import {
  MAX_PATH_CHARS, MAX_PROJECT_CHARS, MAX_TURN_COMMITS, MAX_TURN_FILES, TURN_FILES_EVENT, parseTurnFiles,
} from '../turnFiles';

const HEAD = 'a'.repeat(40);
const FILE = { path: 'game.js', change: 'modified', additions: 2, deletions: 1, hash: 'b'.repeat(40) };
const EVENT = {
  type: TURN_FILES_EVENT, project: 'p1', state: 'ok', base: HEAD, head: HEAD, commits: 0,
  config_changed: false, truncated: false, approximate: false, unlisted: 0, files: [FILE],
};
const { type: _type, ...STORED } = EVENT;

describe('parseTurnFiles', () => {
  it('keeps a card of the right shape, without the event type', () => {
    expect(parseTurnFiles(EVENT)).toEqual(STORED);
    expect(parseTurnFiles({ ...EVENT, state: 'busy', base: null, head: null, commits: null, files: [] }))
      .toMatchObject({ state: 'busy', commits: null, files: [] });
    expect(parseTurnFiles({ ...EVENT, files: [{ ...FILE, change: 'added', additions: null, deletions: null, hash: null }] }))
      .not.toBeNull();
  });

  it('keeps a card without a project (the id was too long to send)', () => {
    expect(parseTurnFiles({ ...EVENT, project: null })).toMatchObject({ project: null, files: [FILE] });
  });

  it.each(['busy', 'failed', 'too_large', 'timeout', 'unsupported', 'no_git', 'outside'])(
    'keeps a card whose turn was not compared (%s)',
    (state) => {
      expect(parseTurnFiles({ ...EVENT, state, files: [] })).toMatchObject({ state });
    },
  );

  it.each([
    ['empty project', { project: '' }],
    ['project not text', { project: 1 }],
    ['state', { state: 'weird' }],
    ['base', { base: 'zz' }],
    ['commits below zero', { commits: -1 }],
    ['commits as a flag', { commits: true }],
    ['commits over the cap', { commits: MAX_TURN_COMMITS + 1 }],
    ['unlisted as text', { unlisted: '3' }],
    ['flag as text', { truncated: 'yes' }],
    ['project too long', { project: 'p'.repeat(MAX_PROJECT_CHARS + 1) }],
    ['files as text', { files: 'game.js' }],
    ['too many files', { files: Array(MAX_TURN_FILES + 1).fill(FILE) }],
    ['path not text', { files: [{ ...FILE, path: 1 }] }],
    ['path too long', { files: [{ ...FILE, path: 'x'.repeat(MAX_PATH_CHARS + 1) }] }],
    ['unknown change', { files: [{ ...FILE, change: 'renamed' }] }],
    ['negative lines', { files: [{ ...FILE, additions: -1 }] }],
    ['upper-case hash', { files: [{ ...FILE, hash: 'B'.repeat(40) }] }],
  ])('drops the whole card when %s', (_name, change) => {
    expect(parseTurnFiles({ ...EVENT, ...change })).toBeNull();
  });

  it('counts the path in characters like the backend', () => {
    const emoji = '😀'.repeat(MAX_PATH_CHARS);  // 每個 2 個 UTF-16 單位、1 個字
    expect(parseTurnFiles({ ...EVENT, files: [{ ...FILE, path: emoji }] })).not.toBeNull();
  });
});

describe('applyEventToTree with a turn card', () => {
  const tree: TreeHistory = {
    messages: { reply: { id: 'reply', role: 'assistant', content: '回覆', parentId: null, childrenIds: [] } },
    currentId: 'reply',
  };

  it('stores the checked card on the reply and ignores a bad one', () => {
    const next = applyEventToTree(tree, 'reply', EVENT);
    expect(next.messages.reply.changedFiles).toEqual(STORED);
    expect(next.messages.reply.content).toBe('回覆');
    expect(applyEventToTree(tree, 'reply', { ...EVENT, state: 'weird' })).toBe(tree);
  });

  it('is never sent to the model', () => {
    const reply = { ...applyEventToTree(tree, 'reply', EVENT).messages.reply, role: 'assistant' as const };
    const sent = buildApiHistory([{ id: 'u', role: 'user' as const, content: '改一下' }, reply, { id: 'u2', role: 'user' as const, content: '再來' }], 'u2', '再來');
    expect(sent).toEqual([
      { role: 'user', content: '改一下' }, { role: 'assistant', content: '回覆' }, { role: 'user', content: '再來' },
    ]);
  });
});

describe('turn_files passes the SSE event whitelist', () => {
  const fetchMock = vi.fn();
  beforeEach(() => {
    window.localStorage.clear();
    fetchMock.mockReset();
    vi.stubGlobal('fetch', fetchMock);
  });
  afterEach(() => vi.unstubAllGlobals());

  it('reaches onEvent instead of being dropped', async () => {
    const body = `data: ${JSON.stringify(EVENT)}\ndata: [DONE]\n`;
    fetchMock.mockResolvedValue(new Response(body, { status: 200, headers: { 'Content-Type': 'text/event-stream' } }));
    const events: Record<string, unknown>[] = [];
    await new Promise<void>((resolve) => {
      void fetchChatStream(
        [{ role: 'user', content: 'hi' }],
        { provider: 'proxy', baseUrl: 'http://proxy.test', model: 'm', protocol: 'openai' },
        () => {}, () => resolve(), () => resolve(), (e) => events.push(e),
      );
    });
    expect(events.map(e => e.type)).toContain(TURN_FILES_EVENT);
  });
});
