import { describe, expect, it } from 'vitest';
import { isBusyStatus, mostUrgentStatus, parseSessionActivity, type SessionWorkStatus } from '../session_activity';

const AWAITING: SessionWorkStatus = { kind: 'awaiting' };
const REPLYING: SessionWorkStatus = { kind: 'replying' };
const HEARTBEAT: SessionWorkStatus = { kind: 'heartbeat', current: 2, total: 5 };
const UNSEEN: SessionWorkStatus = { kind: 'unseen' };

describe('mostUrgentStatus：等您處理 ＞ 工作中 ＞ 小點', () => {
  it.each([
    [[UNSEEN, REPLYING, AWAITING], AWAITING],
    [[UNSEEN, HEARTBEAT], HEARTBEAT],
    [[UNSEEN, null], UNSEEN],
    [[REPLYING, HEARTBEAT], REPLYING],
    [[null, undefined], null],
    [[], null],
  ] as const)('%j → %j', (statuses, expected) => {
    expect(mostUrgentStatus([...statuses])).toEqual(expected);
  });
});

describe('isBusyStatus：小點不算在工作', () => {
  it.each([
    [AWAITING, true],
    [REPLYING, true],
    [HEARTBEAT, true],
    [UNSEEN, false],
    [null, false],
  ] as const)('%j → %s', (status, expected) => {
    expect(isBusyStatus(status)).toBe(expected);
  });
});

describe('parseSessionActivity：看不懂的回應當成查詢失敗', () => {
  const valid = {
    streams: ['s1'],
    background: [{ session_id: 'b1', kind: 'heartbeat', current: 2, total: 5 }],
    finished: [{ session_id: 'f1', finished_at: 10 }],
    commands: ['s1'],
    subagents: [
      { call_id: 'call_1', session_id: 's1', label: 'look-1', goal_preview: '看一下 a.py', started_at: 5 },
      { call_id: null, session_id: 's1', label: 'secret', goal_preview: null, started_at: 6 },
    ],
    cursor: 10,
  };

  it('接受合約裡的形狀', () => {
    expect(parseSessionActivity(valid)).toEqual(valid);
  });

  it.each([['舊後端沒給', undefined], ['不是陣列', 's1'], ['不是編號', [1]]])('背景指令%s：當成沒有，其他照用', (_name, commands) => {
    expect(parseSessionActivity({ ...valid, commands })).toEqual({ ...valid, commands: [] });
  });

  it('舊後端沒有 subagents：當成沒有子代理在跑', () => {
    const { subagents: _ignored, ...old } = valid;
    expect(parseSessionActivity(old)).toEqual({ ...old, subagents: [] });
  });

  it('排隊中的欄位可有可無：舊後端沒給時整份清單照用（ADR-0391）', () => {
    const subagents = [{ ...valid.subagents[0], waiting: true }, valid.subagents[1]];
    expect(parseSessionActivity({ ...valid, subagents })?.subagents).toEqual(subagents);
  });

  it.each([
    ['不是陣列', 'x'],
    ['缺對話', [{ call_id: 'c', label: 'l', goal_preview: null, started_at: 1 }]],
    ['代號不是字串', [{ call_id: 'c', session_id: 's', label: 1, goal_preview: null, started_at: 1 }]],
    ['目標是數字', [{ call_id: 'c', session_id: 's', label: 'l', goal_preview: 3, started_at: 1 }]],
    ['開始時間不是整數', [{ call_id: 'c', session_id: 's', label: 'l', goal_preview: null, started_at: 1.5 }]],
    ['工具編號是數字', [{ call_id: 1, session_id: 's', label: 'l', goal_preview: null, started_at: 1 }]],
  ])('subagents %s：只丟掉子代理，其他照用', (_name, subagents) => {
    expect(parseSessionActivity({ ...valid, subagents })).toEqual({ ...valid, subagents: [] });
  });

  it.each([
    ['不是物件', null],
    ['陣列', []],
    ['沒有 cursor', { ...valid, cursor: undefined }],
    ['cursor 不是整數', { ...valid, cursor: 1.5 }],
    ['streams 不是字串陣列', { ...valid, streams: [1] }],
    ['background 缺進度', { ...valid, background: [{ session_id: 'b1', kind: 'heartbeat' }] }],
    ['finished 缺時間', { ...valid, finished: [{ session_id: 'f1' }] }],
  ])('%s', (_name, value) => {
    expect(parseSessionActivity(value)).toBeNull();
  });
});
