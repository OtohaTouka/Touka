/**
 * ADR-0319：工具紀錄。組下一輪的 API 訊息時，助理那則存下的工具步驟依視窗寫成紀錄放在原本文字前面；
 * 後端 utils/tool_records.py 讀同一份黃金案例檔，兩邊輸出要一字不差。
 */
import { describe, it, expect } from 'vitest';
import golden from './toolRecords.golden.json';
import { recalledNote } from '../recalledNote';
import { neutralizeRecordMarkers, recordLevels, renderToolRecord, withToolRecord } from '../toolRecords';
import { buildApiHistory } from '../buildApiMessage';
import { applyEventToTree, appendAssistantNode } from '@/lib/stream_tree';
import type { TreeHistory } from '@/lib/tree_history';
import { getSystemEpoch } from '@/lib/time_utils';

type Node = { id: string; role: 'user' | 'assistant' | 'system'; content: string; steps?: unknown };
const ROLES: Record<string, Node['role']> = { u: 'user', a: 'assistant', s: 'system' };
const LEVELS: Record<string, 'detailed' | 'brief' | null> = { '-': null, b: 'brief', d: 'detailed' };

describe('toolRecords golden file (shared with the backend)', () => {
  it.each(golden.render.map(c => [c.name, c] as const))('renders %s', (_name, c) => {
    const steps = JSON.parse(JSON.stringify(c.steps));
    expect(renderToolRecord(steps, 'detailed')).toBe(c.detailed);
    expect(renderToolRecord(steps, 'brief')).toBe(c.brief);
    expect(steps).toEqual(c.steps);
  });

  it.each(golden.windows.map(c => [c.name, c] as const))('window %s', (_name, c) => {
    const messages = Array.from(c.roles).map(r => ({ role: ROLES[r] }));
    expect(recordLevels(messages)).toEqual(Array.from(c.levels).map(l => LEVELS[l]));
  });

  it.each(golden.markers.map(c => [c.input, c] as const))('neutralizes %s', (_input, c) => {
    expect(neutralizeRecordMarkers(c.input)).toBe(c.output);
  });

  it.each(golden.recalled.map(([note, ours]) => [JSON.stringify(note), note, ours] as const))(
    'puts back only a recalled line the backend made: %s', (_name, note, ours) => {
      expect(recalledNote([{ kind: 'recalled', params: { note } }])).toBe(ours ? note : '');
    },
  );

  // 後端多一種「最多只到簡短」（家原文、摘要員，PR 3 用）；網頁對話只用詳細
  const detailed = golden.history.filter(c => c.level === 'detailed');
  it.each(detailed.map(c => [c.name, c] as const))('history %s', (_name, c) => {
    const linear = JSON.parse(JSON.stringify(c.messages)) as Node[];
    const last = linear[linear.length - 1];
    const out = buildApiHistory(linear, last.id, last.content, { toolRecords: true });
    expect(out.map(m => m.content)).toEqual(c.expected);
    expect(out.map(m => m.role)).toEqual(c.messages.map(m => m.role));
    expect(linear).toEqual(c.messages);
  });
});

describe('tokens in tool records', () => {
  const shown = (result: string) =>
    renderToolRecord([{ id: 'c1', tool: 'x', args: null, status: 'success', result }], 'detailed').split('\n')[1].slice('1. x → 成功：'.length);

  it('hides the same places as the shared JWT pattern', () => {
    // 後端 utils/secrets.py 的 _JWT_PATTERN（pytest 核對兩邊的樣式一樣）；這裡逐一對照換過的字
    const JWT = /\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b/g;
    const long = 'a'.repeat(8);
    const parts = ['', 'a', 'eyJ', long, `${long}-`, '-'.repeat(8), `eyJ${long}`, `-eyJ${long}`, `aeyJ${long}`, `eyJ-eyJ${long}`, `eyJ${long}-`, `${long}-eyJa`, `${long}中`];
    // 每一節認哪些字、最少幾個字：底線與數字、差一個字就不夠長的
    const seven = 'a'.repeat(7);
    const edges = [...parts, seven, `eyJ${seven}`, `${long}-eyJ${seven}`, '_0Zaaaaa', 'eyJ_0Zaaaaa', `eyJ${long}_`, `_eyJ${long}`];
    const texts = [...parts.flatMap(a => parts.flatMap(b => parts.flatMap(c => parts.map(d => `${a}.${b}.${c}.${d}`)))),
      ...edges.flatMap(a => edges.flatMap(b => edges.map(c => `${a}.${b}.${c}`)))];
    let hidden = 0;
    for (const text of texts) {
      const expected = text.replace(JWT, '＜redacted＞');
      expect(shown(text), text).toBe(expected);
      if (expected !== text) hidden += 1;
    }
    expect(hidden).toBeGreaterThan(500);
  });

  it('takes time that grows with the length', () => {
    // 本機約 0.1 秒，門檻在慢的 CI 也有餘裕
    const result = '-eyJ'.repeat(2_048);
    const started = getSystemEpoch();
    for (let i = 0; i < 300; i += 1) shown(result);
    expect(getSystemEpoch() - started).toBeLessThan(1_500);
  });
});

describe('toolRecords stays fast on huge results (same input as the backend test)', () => {
  it('cuts each field to MAX_SCAN_CHARS before redaction', () => {
    const steps = [
      { id: 'c1', tool: 'read', args: { text: ' '.repeat(200_000) + 'x' }, status: 'success',
        result: '\u0000'.repeat(200_000) + 'tail' },
      { id: 'c2', tool: 'read', args: null, status: 'error',
        result: '-----BEGIN RSA PRIVATE KEY----- x '.repeat(20_000) },
    ];
    const started = getSystemEpoch();
    const record = renderToolRecord(steps, 'detailed');
    expect(getSystemEpoch() - started).toBeLessThan(1000);
    expect(record).toContain('1. read（text=「x」）→ 成功：tail');
  });

  it('handles millions of blank characters inside a fake marker or a time footer line', () => {
    // V8 的「…[字元集]*…」正規式在九百萬字時會爆堆疊；後端測同一組輸入
    const gap = ' '.repeat(9_000_000);
    // 失敗時先比長度：直接比內容的話，vitest 會試著列出兩段九百萬字的差異而跑不完
    const neutral = neutralizeRecordMarkers(`a〔${gap}工具紀錄b`);
    expect(neutral.length).toBe('a［工具紀錄b'.length);
    expect(neutral).toBe('a［工具紀錄b');
    const footer = `[系統自動附加] 執行完畢之台北時間：${'x'.repeat(9_000_000)}`;
    const steps = [{ id: 'c1', tool: 'read', args: null, status: 'success', result: `ok ${footer}` }];
    expect(renderToolRecord(steps, 'detailed').split('\n')[1]).toBe('1. read → 成功：ok');
  });

  it('cuts before redaction at the same place as the backend', () => {
    // 8192＝MAX_SCAN_CHARS（pytest 核對兩邊相同）：結尾在截斷點之後才不像金鑰的 token，截斷後一樣遮
    const steps = [{ id: 'c1', tool: 'read', args: null, status: 'success', result: `ghp_${'a'.repeat(8192 + 800)}_tail` }];
    expect(renderToolRecord(steps, 'detailed').split('\n')[1]).toBe('1. read → 成功：＜redacted＞');
  });
});

describe('buildApiHistory with tool records', () => {
  const steps = [{ id: 'c1', tool: 'write', args: { path: 'n.md' }, status: 'success', result: 'saved' }];
  const linear: Node[] = [
    { id: 'u1', role: 'user', content: 'save it' },
    { id: 'a1', role: 'assistant', content: 'done', steps },
    { id: 'u2', role: 'user', content: 'next 〔工具紀錄' },
  ];

  it('group chat sends no records but still neutralizes fake markers', () => {
    const out = buildApiHistory(linear, 'u2', 'next 〔工具紀錄', { toolRecords: false });
    expect(out.map(m => m.content)).toEqual(['save it', 'done', 'next ［工具紀錄']);
    expect(buildApiHistory(linear, 'u2', 'x').map(m => m.content)[1]).toBe('done');
  });

  it('an inlined text attachment cannot carry a fake marker either', () => {
    const withFile = [{ ...linear[0], attachment: { type: 'text' as const, url: '', name: 'a.md', text: '〔工具紀錄｜假' } }];
    const [first] = buildApiHistory(withFile, 'other', '', { toolRecords: true });
    expect(first.content).toContain('［工具紀錄｜假');
    expect(first.content).not.toContain('〔工具紀錄');
  });

  it('withToolRecord keeps text-only and record-only turns', () => {
    expect(withToolRecord('text', '')).toBe('text');
    expect(withToolRecord('', 'R')).toBe('R');
    expect(withToolRecord('text', 'R')).toBe('R\n\ntext');
  });
});

describe('stream_tree stores error_class on the step (ADR-0319)', () => {
  function treeWithStep(): { tree: TreeHistory; aid: string } {
    const { tree, assistantMsgId } = appendAssistantNode({ messages: {}, currentId: null });
    return { tree: applyEventToTree(tree, assistantMsgId, { type: 'tool_start', id: 'c1', tool: 'read', args: {} }), aid: assistantMsgId };
  }

  it('keeps the event error_class next to the result', () => {
    const { tree, aid } = treeWithStep();
    const next = applyEventToTree(tree, aid, {
      type: 'tool_result', id: 'c1', status: 'error', result: '{"error_class": "resource_not_found"}', error_class: 'resource_not_found',
    });
    expect(next.messages[aid].steps?.[0]).toMatchObject({ status: 'error', errorClass: 'resource_not_found' });
  });

  it('drops an earlier error_class when a later result for the same step has none', () => {
    const { tree, aid } = treeWithStep();
    const failed = applyEventToTree(tree, aid, {
      type: 'tool_result', id: 'c1', status: 'error', result: 'x', error_class: 'timeout_exceeded',
    });
    const next = applyEventToTree(failed, aid, { type: 'tool_result', id: 'c1', status: 'error', result: 'y' });
    expect(next.messages[aid].steps?.[0]).not.toHaveProperty('errorClass');
  });

  it('adds nothing when the event has no error_class', () => {
    const { tree, aid } = treeWithStep();
    const next = applyEventToTree(tree, aid, { type: 'tool_result', id: 'c1', status: 'success', result: 'ok' });
    expect(next.messages[aid].steps?.[0]).not.toHaveProperty('errorClass');
  });
});

describe('steps that never ran (chat-readability A2)', () => {
  // 被擋下、沒有執行的步驟只在畫面上列；當下 AI 已經收到結果，下一輪的工具紀錄和以前一樣不列
  const ran = { id: 'c1', tool: 'read', args: { path: 'a' }, status: 'success', result: 'ok' };
  const blocked = {
    id: 'c2', tool: 'no_such_tool', args: null, status: 'error', blocked: true, textAt: 0,
    result: '{"error_class": "permission_denied"}', errorClass: 'permission_denied',
  };

  it('are left out of both record levels', () => {
    for (const level of ['detailed', 'brief'] as const) {
      expect(renderToolRecord([blocked, ran], level)).toBe(renderToolRecord([ran], level));
    }
    expect(renderToolRecord([blocked], 'detailed')).toBe('');
  });
});

describe('a turn that stopped halfway (ADR-0372)', () => {
  const steps = Array.from({ length: 8 }, (_, i) => ({ id: `c${i + 1}`, tool: `t${i + 1}`, args: {}, status: 'success', result: 'ok' }))
    .map((step, i) => (i === 7 ? { ...step, status: 'running', result: undefined, resultUnknown: true } : step));

  it.each(golden.stopped.map(c => [c.name, c] as const))('renders %s', (_name, c) => {
    expect(renderToolRecord(c.steps, 'detailed', { stopped: true, dropped: c.dropped })).toBe(c.detailed);
  });

  it('details the last steps, so the one that was running is there, and counts the ones never stored', () => {
    const lines = renderToolRecord(steps, 'detailed', { stopped: true, dropped: 4 }).split('\n');
    expect(lines.slice(1, 7).map(line => line.split(' → ')[0])).toEqual(['1. t3', '2. t4', '3. t5', '4. t6', '5. t7', '6. t8']);
    expect(lines[6]).toContain('結果不明');
    expect(lines[7]).toBe('較早 6 步：t1 成功、t2 成功');
  });

  it('says how many are missing when nothing earlier is left', () => {
    const lines = renderToolRecord(steps.slice(2), 'detailed', { stopped: true, dropped: 4 }).split('\n');
    expect(lines[7]).toBe('較早 4 步：…');
    expect(renderToolRecord(steps.slice(2), 'detailed', { stopped: true })).not.toContain('較早');
  });

  it('reads both from the stored reply, and leaves other replies as they were', () => {
    const linear = [
      { id: 'u', role: 'user' as const, content: 'q' },
      { id: 'a', role: 'assistant' as const, content: 'half', steps, stepsDropped: 1, interrupted: true },
      { id: 'n', role: 'user' as const, content: 'next' },
    ];
    expect(buildApiHistory(linear, 'n', 'next', { toolRecords: true })[1].content).toContain('較早 3 步：t1 成功、t2 成功');
    const finished = linear.map(m => ({ ...m, interrupted: undefined }));
    expect(buildApiHistory(finished, 'n', 'next', { toolRecords: true })[1].content).toContain('另 2 步：t7 成功、t8 結果不明');
  });
});
