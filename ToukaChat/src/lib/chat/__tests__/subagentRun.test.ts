/** 子代理做了什麼（ADR-0359 PR 3）：讀取入口的回應轉成畫面用的形狀。 */
import { describe, expect, it } from 'vitest';
import { parseSubagentRun } from '../subagentRun';

const STEP = { id: 's1', tool: 'read', args: { path: 'a' }, status: 'success', result: 'ok', textAt: 3, finishedAt: 5, durationMs: 2 };
const body = (extra: Record<string, unknown> = {}) => ({
  state: 'finished', label: 't', outcome: 'done', started_at: 1, finished_at: 2,
  steps: [STEP], steps_dropped: 0, notices: [], output_chars: 9, ...extra,
});

describe('parseSubagentRun', () => {
  it('步驟、結果種類與字數照搬', () => {
    const view = parseSubagentRun(body());
    expect(view).toMatchObject({ state: 'finished', outcome: 'done', startedAt: 1, stepsDropped: 0, outputChars: 9 });
    expect(view?.steps).toEqual([expect.objectContaining({ id: 's1', tool: 'read', status: 'success', finishedAt: 5, durationMs: 2, blocked: false })]);
  });

  it('壞的步驟只丟那一步', () => {
    const bad = [null, 'x', { id: 's2' }, { id: 1, tool: 'read', status: 'success' }, { id: 's3', tool: 'read', status: 'weird' }];
    expect(parseSubagentRun(body({ steps: [...bad, STEP] }))?.steps.map((s) => s.id)).toEqual(['s1']);
  });

  it('審批與表單的資料不帶進畫面', () => {
    const step = { ...STEP, approval: { execId: 'e', decision: 'rejected' }, interaction: { execId: 'e' } };
    const [parsed] = parseSubagentRun(body({ steps: [step] }))?.steps ?? [];
    expect(parsed).not.toHaveProperty('approval');
    expect(parsed).not.toHaveProperty('interaction');
  });

  it('小提示對得上工具的放那一列，其他另外列；不認得的略過', () => {
    const view = parseSubagentRun(body({
      notices: [
        { kind: 'tool_blocked', params: { call_id: 's1', tool: 'read' } },
        { kind: 'rounds_exhausted', params: { used: 3 } },
        { kind: 'unknown', params: {} }, 'x',
      ],
    }));
    expect(view?.notes.get('s1')?.map((n) => n.kind)).toEqual(['tool_blocked']);
    expect(view?.otherNotes.map((n) => n.kind)).toEqual(['rounds_exhausted']);
  });

  it('子代理自己記下的（ADR-0403）：沒有灰字，也不變成一行看不懂的字', () => {
    const view = parseSubagentRun(body({ notices: [{ kind: 'own_notes', params: { soul: 'Sumi', done: 'saved', id: 'a' } }] }));
    expect(view?.otherNotes).toEqual([]);
  });

  it.each([null, [], 'x', {}, body({ state: 'other' }), body({ steps: 'x' }), body({ notices: null })])(
    '看不懂的整份回 null：%j', (value) => { expect(parseSubagentRun(value)).toBeNull(); },
  );
});
