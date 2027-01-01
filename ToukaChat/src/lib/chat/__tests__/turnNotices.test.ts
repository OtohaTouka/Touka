/**
 * ADR-0322 PR 2b：畫面上的小提示。工具計時、攔截、中斷、警告這類系統說明改由 turn_notice 事件送來，
 * 存在助理節點的 notices（有上限），不進回覆文字、不送給模型；舊回覆裡的日誌行組歷史時拿掉
 * （黃金案例和後端共用 legacyLogLines.golden.json）。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fetchChatStream } from '../../connections';
import { applyEventToTree } from '../../stream_tree';
import type { TreeHistory } from '../../tree_history';
import {
  MAX_NOTICE_CHARS, MAX_NOTICES_PER_NODE, TURN_NOTICE_EVENT, parseTurnNoticeEvent, splitNotices, stripLegacyLogLines,
} from '../turnNotices';
import type { TurnNotice } from '../turnNotices';
import goldenCases from './legacyLogLines.golden.json';

const notice = (kind: string, params: unknown = {}) => ({ type: TURN_NOTICE_EVENT, kind, params, text: '顯示用' });

describe('stripLegacyLogLines', () => {
  it.each(goldenCases)('$name', ({ input, expected }) => {
    expect(stripLegacyLogLines(input)).toBe(expected);
  });
});

describe('parseTurnNoticeEvent', () => {
  it('keeps the kind and the string or integer params, capped', () => {
    const parsed = parseTurnNoticeEvent(notice('tool_finished', {
      tool: 't'.repeat(400), rounds: 3, ratio: 1.5, flag: true, nested: { a: 1 },
    }));
    expect(parsed).toEqual({ kind: 'tool_finished', params: { tool: 't'.repeat(MAX_NOTICE_CHARS), rounds: 3 } });
  });

  it.each([
    ['an unknown kind', notice('made_up')],
    ['an object built-in name', notice('constructor')],
    ['params that are not an object', notice('tool_finished', 'x')],
    ['another event type', { type: 'log', kind: 'tool_finished', params: {} }],
  ])('rejects %s', (_label, event) => {
    expect(parseTurnNoticeEvent(event)).toBeNull();
  });
});

describe('applyEventToTree with notices', () => {
  const tree: TreeHistory = {
    messages: { reply: { id: 'reply', role: 'assistant', content: '回覆', parentId: null, childrenIds: [] } },
    currentId: 'reply',
  };

  it('appends notices to the reply up to the cap and never touches the text', () => {
    let next = tree;
    for (let i = 0; i < MAX_NOTICES_PER_NODE + 1; i += 1) {
      next = applyEventToTree(next, 'reply', notice('tool_finished', { tool: 'read' }));
    }
    next = applyEventToTree(next, 'reply', notice('made_up'));
    next = applyEventToTree(next, 'reply', notice('tool_failed', { tool: 'late' }));
    expect(next.messages.reply.content).toBe('回覆');
    expect(next.messages.reply.notices).toHaveLength(MAX_NOTICES_PER_NODE);
    expect(new Set(next.messages.reply.notices?.map((n) => n.kind))).toEqual(new Set(['tool_finished']));
    expect(next.messages.reply.notices?.[0]).toEqual({ kind: 'tool_finished', params: { tool: 'read' } });
    expect(tree.messages.reply.notices).toBeUndefined();
  });
});

describe('a full list of notices', () => {
  it('drops a tool timing before a tool failure', () => {
    const start: TreeHistory = {
      messages: { reply: { id: 'reply', role: 'assistant', content: '', parentId: null, childrenIds: [] } },
      currentId: 'reply',
    };
    const fill = (rest: 'tool_finished' | 'tool_failed') => [notice('tool_failed', { tool: 'first' }),
      ...Array.from({ length: MAX_NOTICES_PER_NODE - 1 }, () => notice(rest, { tool: 'read' })), notice('review_grant_created', { grant_id: 'g1' })]
      .reduce((tree, event) => applyEventToTree(tree, 'reply', event), start).messages.reply.notices ?? [];
    expect(fill('tool_finished')[0]).toEqual({ kind: 'tool_failed', params: { tool: 'first' } });
    const failures = fill('tool_failed');
    expect(failures[0]).toEqual({ kind: 'tool_failed', params: { tool: 'read' } });
    expect(failures.at(-1)?.kind).toBe('review_grant_created');
  });

  it('still takes a change to the permission list, in place of the oldest tool note', () => {
    const start: TreeHistory = {
      messages: { reply: { id: 'reply', role: 'assistant', content: '', parentId: null, childrenIds: [] } },
      currentId: 'reply',
    };
    const events = [notice('interrupted'), ...Array.from({ length: MAX_NOTICES_PER_NODE }, () => notice('tool_finished', { tool: 'read' })),
      notice('review_grant_created', { grant_id: 'g1' }), notice('review_grant_revoked', { grant_id: 'g0' })];
    const kinds = events.reduce((tree, event) => applyEventToTree(tree, 'reply', event), start).messages.reply.notices?.map((n) => n.kind);
    expect(kinds).toHaveLength(MAX_NOTICES_PER_NODE);
    expect(kinds?.slice(0, 2)).toEqual(['interrupted', 'tool_finished']);
    expect(kinds?.slice(-2)).toEqual(['review_grant_created', 'review_grant_revoked']);
  });

  it('many notes never hide what matters more: a later warning and a standing note put away still get in (ADR-0403)', () => {
    const start: TreeHistory = {
      messages: { reply: { id: 'reply', role: 'assistant', content: '', parentId: null, childrenIds: [] } },
      currentId: 'reply',
    };
    const own = (done: string, id: number) => notice('own_notes', { done, id: `fact_${id}` });
    const timing = notice('tool_finished', { tool: 'memory_tools' });
    const events = [timing, own('away_always', 1), ...Array.from({ length: MAX_NOTICES_PER_NODE }, (_, i) => own('saved', 100 + i)),
      notice('review_grant_created', { grant_id: 'g1' }), own('away_always', 2), timing];
    const kept = events.reduce((tree, event) => applyEventToTree(tree, 'reply', event), start).messages.reply.notices ?? [];
    expect(kept.map(({ kind, params }) => params.id ?? kind)).toEqual(
      ['fact_1', ...Array.from({ length: MAX_NOTICES_PER_NODE - 3 }, (_, i) => `fact_${103 + i}`), 'review_grant_created', 'fact_2']);
  });

  it.each(['output_truncated', 'context_compacted', 'presence_lapsed'])('still takes %s, which is about the whole turn (ADR-0372)', kind => {
    const start: TreeHistory = {
      messages: { reply: { id: 'reply', role: 'assistant', content: '', parentId: null, childrenIds: [] } },
      currentId: 'reply',
    };
    const events = [...Array.from({ length: MAX_NOTICES_PER_NODE }, () => notice('tool_finished', { tool: 'read' })), notice(kind)];
    const kinds = events.reduce((tree, event) => applyEventToTree(tree, 'reply', event), start).messages.reply.notices?.map((n) => n.kind);
    expect(kinds).toHaveLength(MAX_NOTICES_PER_NODE);
    expect(kinds?.at(-1)).toBe(kind);
  });
});

describe('clearing earlier tool results many times in one turn (ADR-0368)', () => {
  it('keeps one notice: a later one replaces the earlier in place, even when the list is full', () => {
    const start: TreeHistory = {
      messages: { reply: { id: 'reply', role: 'assistant', content: '', parentId: null, childrenIds: [] } },
      currentId: 'reply',
    };
    const events = [notice('context_trimmed', { count: 1 }), notice('tool_finished', { tool: 'read' }), notice('context_trimmed', { count: 3 })];
    const notices = events.reduce((tree, event) => applyEventToTree(tree, 'reply', event), start).messages.reply.notices;
    expect(notices).toEqual([{ kind: 'context_trimmed', params: { count: 3 } }, { kind: 'tool_finished', params: { tool: 'read' } }]);
    const full = [notice('context_trimmed', { count: 1 }), ...Array.from({ length: MAX_NOTICES_PER_NODE - 1 }, () => notice('tool_finished', { tool: 'read' })),
      notice('context_trimmed', { count: 2 })];
    const kept = full.reduce((tree, event) => applyEventToTree(tree, 'reply', event), start).messages.reply.notices ?? [];
    expect(kept).toHaveLength(MAX_NOTICES_PER_NODE);
    expect(kept[0]).toEqual({ kind: 'context_trimmed', params: { count: 2 } });
  });
});

describe('turn_notice passes the SSE event whitelist', () => {
  const fetchMock = vi.fn();
  beforeEach(() => {
    window.localStorage.clear();
    fetchMock.mockReset();
    vi.stubGlobal('fetch', fetchMock);
  });
  afterEach(() => vi.unstubAllGlobals());

  it('reaches onEvent instead of being dropped', async () => {
    const body = `data: ${JSON.stringify(notice('interrupted'))}\ndata: [DONE]\n`;
    fetchMock.mockResolvedValue(new Response(body, { status: 200, headers: { 'Content-Type': 'text/event-stream' } }));
    const events: Record<string, unknown>[] = [];
    await new Promise<void>((resolve) => {
      void fetchChatStream(
        [{ role: 'user', content: 'hi' }],
        { provider: 'proxy', baseUrl: 'http://proxy.test', model: 'm', protocol: 'openai' },
        () => {}, () => resolve(), () => resolve(), (e) => events.push(e),
      );
    });
    expect(events.map(e => e.type)).toContain(TURN_NOTICE_EVENT);
  });
});

describe('splitNotices (chat-readability A2)', () => {
  const kinds = (list: { kind: string }[]) => list.map(n => n.kind);

  it('puts condensed-content notices in dividers, the stuck one stays a warning (ADR-0369)', () => {
    const notices: TurnNotice[] = [
      { kind: 'context_compacted', params: { before_k: 9, after_k: 3 } },
      { kind: 'person_first', params: {} },
      { kind: 'context_compaction_stuck', params: {} },
    ];
    const { dividers, warnings } = splitNotices(notices, new Set());
    expect(kinds(dividers)).toEqual(['context_compacted', 'person_first']);
    expect(kinds(warnings)).toEqual(['context_compaction_stuck']);
  });

  it('keeps what was brought up out of the warnings (ADR-0385)', () => {
    const parsed = parseTurnNoticeEvent(notice('recalled', { count: 1, session_1: 's', at_1: 5 }));
    expect(parsed).toEqual({ kind: 'recalled', params: { count: 1, session_1: 's', at_1: 5 } });
    const { recalled, warnings, toolNotes } = splitNotices([parsed!], new Set());
    expect([kinds(recalled), warnings, toolNotes]).toEqual([['recalled'], [], []]);
  });

  it('keeps what it told the soul had changed out of the warnings, in its own list (ADR-0397)', () => {
    const params = { v: 1, soul: 'Touka', upto_own: 7, count: 1, kind_1: 'network', before_1: 'on', value_1: 'off', by_1: 'user', at_1: 5 };
    const parsed = parseTurnNoticeEvent(notice('environment_changed', params));
    expect(parsed).toEqual({ kind: 'environment_changed', params });
    const { environment, recalled, warnings, toolNotes } = splitNotices([parsed!], new Set());
    expect([kinds(environment), recalled, warnings, toolNotes]).toEqual([['environment_changed'], [], [], []]);
  });

  it('keeps what the soul wrote down about him out of the warnings, in its own list (ADR-0403)', () => {
    const params = { soul: 'Sumi', done: 'saved', id: 'fact_a' };
    const parsed = parseTurnNoticeEvent(notice('own_notes', params));
    expect(parsed).toEqual({ kind: 'own_notes', params });
    const { ownNotes, environment, recalled, warnings, toolNotes } = splitNotices([parsed!], new Set());
    expect([kinds(ownNotes), environment, recalled, warnings, toolNotes]).toEqual([['own_notes'], [], [], [], []]);
  });

  it('hides a per-tool notice only when a step with the same call id is shown', () => {
    const notices: TurnNotice[] = [
      { kind: 'tool_finished', params: { tool: 'read', time: '10:00', call_id: 'c1' } },
      { kind: 'review_denied', params: { tool: 'exec', call_id: 'gone' } },
      { kind: 'tool_failed', params: { tool: 'old' } },
    ];
    const { toolNotes, warnings, byStep } = splitNotices(notices, new Set(['c1']));
    expect(kinds(toolNotes)).toEqual(['review_denied', 'tool_failed']);
    expect(warnings).toEqual([]);
    // 對到工具列的灰字不丟掉，交給那一列顯示
    expect([...byStep.keys()]).toEqual(['c1']);
    expect(kinds(byStep.get('c1') ?? [])).toEqual(['tool_finished']);
  });

  it('keeps every turn-wide warning apart from the tool notes, in order', () => {
    const notices: TurnNotice[] = [
      { kind: 'rounds_exhausted', params: { rounds: 3 } },
      { kind: 'tool_blocked', params: { tool: 'x' } },
      { kind: 'interrupted', params: {} },
    ];
    const { toolNotes, warnings } = splitNotices(notices, new Set());
    expect(kinds(toolNotes)).toEqual(['tool_blocked']);
    expect(kinds(warnings)).toEqual(['rounds_exhausted', 'interrupted']);
  });

  it.each(['presence_lapsed', 'presence_restored', 'presence_rounds_exhausted'])(
    'accepts the presence kind %s and keeps it apart from the tool notes (ADR-0366)', (kind) => {
      const parsed = parseTurnNoticeEvent(notice(kind, { rounds: 50 }));
      expect(parsed).toEqual({ kind, params: { rounds: 50 } });
      expect(splitNotices([parsed!], new Set()).warnings).toEqual([parsed]);
    },
  );

  it('accepts the reviewer-denied kind from the stream', () => {
    expect(parseTurnNoticeEvent(notice('review_denied', { tool: 'exec', call_id: 'c9' }))).toEqual({
      kind: 'review_denied', params: { tool: 'exec', call_id: 'c9' },
    });
  });
});
