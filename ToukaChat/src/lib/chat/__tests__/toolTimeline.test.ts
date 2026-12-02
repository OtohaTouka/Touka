/**
 * 對話紀錄照順序（chat-readability A2 PR A）：工具步驟記下文字寫到哪裡（textAt）、什麼時候完成，
 * 沒有對應開始事件的結果也建成一步；畫面照位置把文字和工具穿插。
 * 黃金案例和後端 tests/unit/test_tool_timeline.py 共用（後端用 ToolStepCollector 算同一串資料）。
 */
import { afterEach, beforeEach, describe, it, expect, vi } from 'vitest';
import golden from './toolTimeline.golden.json';
import { sseTextDelta } from '../streamText';
import { buildReplyTimeline, hasTimeline } from '../replyTimeline';
import { fetchChatStream } from '@/lib/connections';
import { appendAssistantNode, applyChunkToTree, applyEventToTree } from '@/lib/stream_tree';
import type { ToolStep, TreeHistory } from '@/lib/tree_history';

const EMPTY: TreeHistory = { messages: {}, currentId: null } as unknown as TreeHistory;

function project(step: ToolStep): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const key of golden.projection) {
    const value = (step as unknown as Record<string, unknown>)[key];
    if (value !== undefined) out[key] = value;
  }
  return out;
}

type Delivered = { text: string } | { event: Record<string, unknown> };

/** 照實際的串流解析（fetchChatStream → dispatchSseLine）把資料送一遍，記下文字與事件的先後。 */
async function deliver(payloads: unknown[]): Promise<Delivered[]> {
  const body = payloads.map(p => `data: ${JSON.stringify(p)}\n`).join('') + 'data: [DONE]\n';
  fetchMock.mockResolvedValue(new Response(body, { status: 200, headers: { 'Content-Type': 'text/event-stream' } }));
  const delivered: Delivered[] = [];
  await new Promise<void>((resolve) => {
    void fetchChatStream(
      [{ role: 'user', content: 'hi' }],
      { provider: 'proxy', baseUrl: 'http://proxy.test', model: 'm', protocol: 'openai' },
      (text) => delivered.push({ text }), () => resolve(), () => resolve(), (event) => delivered.push({ event }),
    );
  });
  return delivered;
}

/** 照 StreamRegistryProvider 的做法：文字累加後寫進 content，事件交給 applyEventToTree。 */
function replay(delivered: Delivered[]): ToolStep[] {
  const { tree: start, assistantMsgId } = appendAssistantNode(EMPTY, 'a');
  let tree = start;
  let text = '';
  for (const item of delivered) {
    if ('text' in item) {
      text += item.text;
      tree = applyChunkToTree(tree, assistantMsgId, text);
    } else {
      tree = applyEventToTree(tree, assistantMsgId, item.event);
    }
  }
  return tree.messages[assistantMsgId].steps ?? [];
}

const fetchMock = vi.fn();

describe('toolTimeline golden file (shared with the backend collector)', () => {
  beforeEach(() => {
    window.localStorage.clear();
    fetchMock.mockReset();
    vi.stubGlobal('fetch', fetchMock);
  });
  afterEach(() => vi.unstubAllGlobals());

  it.each(golden.cases.map(c => [c.name, c] as const))('%s', async (_name, c) => {
    const expected = c.steps.map(step => {
      const { only: _only, ...rest } = step as Record<string, unknown>;
      return rest;
    });
    expect(replay(await deliver(c.payloads)).map(project)).toEqual(expected);
  });
});

describe('sseTextDelta counts text the way the stream does', () => {
  it.each([
    [{ choices: [{ delta: { content: 'ab' } }] }, 'ab'],
    [{ choices: [{ delta: { reasoning_content: '想', content: 'ab' } }] }, ''],
    [{ choices: [{ delta: { reasoning_content: '', content: 'ab' } }] }, 'ab'],
    // 思考欄位不是字串（上游格式不對）：兩端都當沒有思考、照算文字
    [{ choices: [{ delta: { reasoning_content: [], content: 'ab' } }] }, 'ab'],
    [{ choices: [{ delta: { reasoning_content: {}, content: 'ab' } }] }, 'ab'],
    [{ choices: [{ delta: { reasoning_content: ['x'], content: 'ab' } }] }, 'ab'],
    [{ type: 'content_block_delta', delta: { text: 't' } }, 't'],
    [{ type: 'content_block_delta', delta: { text: '' } }, ''],
    [{ choices: [] }, ''],
    [{ choices: [null] }, ''],
    [{ choices: [{ delta: null }] }, ''],
    [{ choices: 'x' }, ''],
    [{ choices: [{ delta: { content: null } }] }, ''],
    [[1, 2], ''],
    ['text', ''],
    [null, ''],
  ])('%j → %j', (payload, text) => {
    expect(sseTextDelta(payload)).toBe(text);
  });
});

const step = (id: string, textAt?: number, extra: Partial<ToolStep> = {}): ToolStep =>
  ({ id, tool: `t_${id}`, args: {}, status: 'success', ...(textAt === undefined ? {} : { textAt }), ...extra });

describe('buildReplyTimeline', () => {
  it('cuts the text where each round called its tools', () => {
    const parts = buildReplyTimeline('先看一下。好了。', [step('c1', 5), step('c2', 5)]);
    expect(parts).toEqual([
      { kind: 'text', text: '先看一下。' },
      { kind: 'tools', steps: [step('c1', 5), step('c2', 5)] },
      { kind: 'text', text: '好了。' },
    ]);
  });

  it('puts tools called before any text first and keeps the start order at one position', () => {
    const parts = buildReplyTimeline('答', [step('c2', 0), step('c1', 0), step('c3', 1)]);
    expect(parts.map(p => (p.kind === 'text' ? p.text : p.steps.map(s => s.id)))).toEqual([
      ['c2', 'c1'], '答', ['c3'],
    ]);
  });

  it('merges tool groups separated only by blank text and drops blank text', () => {
    const parts = buildReplyTimeline('前\n\n  後', [step('c1', 1), step('c2', 3)]);
    expect(parts.map(p => (p.kind === 'text' ? p.text : p.steps.map(s => s.id)))).toEqual([
      '前', ['c1', 'c2'], '  後',
    ]);
  });

  it('clamps positions into the text and puts steps without a position after the last text', () => {
    const parts = buildReplyTimeline('ab', [step('late', 99), step('old'), step('neg', -3)]);
    expect(parts.map(p => (p.kind === 'text' ? p.text : p.steps.map(s => s.id)))).toEqual([
      ['neg'], 'ab', ['late', 'old'],
    ]);
  });

  it('ignores positions that are not finite integers', () => {
    const odd = [step('a', Number.NaN), step('b', 1.5), { ...step('c'), textAt: '1' as unknown as number }];
    expect(hasTimeline(odd)).toBe(false);
    expect(hasTimeline([step('d', 0)])).toBe(true);
    expect(hasTimeline(undefined)).toBe(false);
  });

  it('returns just the text when there are no steps', () => {
    expect(buildReplyTimeline('hi', [])).toEqual([{ kind: 'text', text: 'hi' }]);
    expect(buildReplyTimeline('', [])).toEqual([]);
  });
});
