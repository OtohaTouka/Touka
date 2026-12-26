import { describe, expect, it } from 'vitest';
import fixture from '../../../../tests/fixtures/sliding_window_trim.json';
import type { Session } from '@/lib/types';
import type { TreeHistory } from '@/lib/tree_history';
import { graftOntoTrim } from '../trim_graft';

// 範例由後端真的剪裁函式驗過（test_tree_cut.py），兩邊不會各寫各的（ADR-0302）
const tree = (value: unknown): TreeHistory => structuredClone(value) as TreeHistory;
const session = (messages: TreeHistory, extra: Partial<Session> = {}): Session =>
  ({ id: 's', title: 'home', messages, updatedAt: 1, context_summary: 'old summary', ...extra });
const base = () => session(tree(fixture.before));
const trimmed = (edit: (messages: TreeHistory) => void = () => {}, extra: Partial<Session> = {}) => {
  const messages = tree(fixture.after);
  edit(messages);
  return session(messages, { context_summary: 'new summary', ...extra });
};
const withNext = (parent: string): Session => {
  const local = base();
  local.messages.messages[parent].childrenIds.push('u8');
  local.messages.messages.u8 = { id: 'u8', role: 'user', content: 'next', parentId: parent, childrenIds: [] };
  local.messages.currentId = 'u8';
  return local;
};

describe('graftOntoTrim（ADR-0302）', () => {
  it('下一則接在剪過的存檔上：留下的分支還在，被剪的節點、剪掉的分支與舊摘要都不寫回去', () => {
    const result = graftOntoTrim(trimmed(), base(), withNext('n7'))!;
    expect(Object.keys(result.messages.messages).sort()).toEqual(['b5', 'n4', 'n5', 'n6', 'n7', 'u8']);
    expect(result.messages.messages.n4.parentId).toBeNull();
    expect(result.messages.messages.n4.childrenIds).toEqual(['n5', 'b5']);
    expect(result.messages.messages.b5).toMatchObject({ parentId: 'n4', content: 'kept-range branch' });
    expect(result.messages.messages.n7.childrenIds).toEqual(['u8']);
    expect(result.messages.currentId).toBe('u8');
    expect(result.context_summary).toBe('new summary');
  });

  it('這一頁新建的對話少了後端補上的欄位（模式、專案等）：只比這一頁有的欄位，照樣接', () => {
    const local = withNext('n7');
    const confirmed = base();
    for (const session of [local, confirmed]) delete session.context_summary;
    const stored = trimmed(() => {}, { auth_level: 'Manual', project_id: null, active_skills: [], active_mcp_servers: [] });
    expect(graftOntoTrim(stored, confirmed, local)?.messages.currentId).toBe('u8');
  });

  it('剪裁之後本機刪掉最後一則：被刪的那則不寫回去', () => {
    const local = base();
    delete local.messages.messages.n7;
    local.messages.messages.n6.childrenIds = [];
    local.messages.currentId = 'n6';
    const result = graftOntoTrim(trimmed(), base(), local)!;
    expect(Object.keys(result.messages.messages).sort()).toEqual(['b5', 'n4', 'n5', 'n6']);
    expect(result.messages.messages.n6.childrenIds).toEqual([]);
  });

  it('剪裁之後本機切分只留最後兩則：切掉的不寫回去，第一則沒有上一層', () => {
    const local = base();
    for (const id of ['n0', 'n1', 'b1', 'n2', 'n3', 'n4', 'n5', 'b5']) delete local.messages.messages[id];
    local.messages.messages.n6.parentId = null;
    const result = graftOntoTrim(trimmed(), base(), local)!;
    expect(Object.keys(result.messages.messages).sort()).toEqual(['n6', 'n7']);
    expect(result.messages.messages.n6.parentId).toBeNull();
  });

  it('樹讀不懂（空的扁平格式、節點是空的）：不丟例外，當成不是剪裁', () => {
    expect(graftOntoTrim(trimmed(), session([] as unknown as TreeHistory), withNext('n7'))).toBeNull();
    const broken = session({ messages: { n0: null }, currentId: 'n0' } as unknown as TreeHistory);
    expect(graftOntoTrim(trimmed(), broken, withNext('n7'))).toBeNull();
  });

  it.each([['半截', ''], ['全文，步驟可能還停在執行中', undefined]])('按停止時後端已經寫完又剪過：不蓋掉。畫面上是%s', (_kind, content) => {
    const confirmed = base();
    delete confirmed.messages.messages.n7;
    confirmed.messages.messages.n6.childrenIds = [];
    confirmed.messages.currentId = 'n6';
    const local = base();
    local.messages.messages.n7 = { ...local.messages.messages.n7, generationStopped: true, ...(content !== undefined && { content }) };
    expect(graftOntoTrim(trimmed(), confirmed, local)).toBeNull();
    local.messages.messages.n7 = base().messages.messages.n7;
    expect(graftOntoTrim(trimmed(), confirmed, local)).not.toBeNull();
  });

  it('逾時那條路：存檔最後是這一輪的文字版，畫面還沒確認過它，換成本機的富版', () => {
    const confirmed = base();
    delete confirmed.messages.messages.n7;
    confirmed.messages.messages.n6.childrenIds = [];
    confirmed.messages.currentId = 'n6';
    const stored = trimmed(messages => { delete messages.messages.n7.steps; });
    const result = graftOntoTrim(stored, confirmed, base())!;
    expect(Object.keys(result.messages.messages).sort()).toEqual(['b5', 'n4', 'n5', 'n6', 'n7']);
    expect(result.messages.messages.n7.steps).toEqual([{ tool: 'x' }]);
    expect(result.messages.messages.n7.parentId).toBe('n6');
  });

  it.each([
    ['心跳或別的裝置多寫了一則', trimmed(messages => {
      messages.messages.n7.childrenIds = ['h8'];
      messages.messages.h8 = { id: 'h8', role: 'user', content: 'heartbeat', parentId: 'n7', childrenIds: [] };
      messages.currentId = 'h8';
    })],
    ['留下的內容被改過', trimmed(messages => { messages.messages.n5.content = 'edited elsewhere'; })],
    ['標題被改過', trimmed(() => {}, { title: 'renamed elsewhere' })],
    ['沒有剪掉任何一則', session(tree(fixture.before), { context_summary: 'new summary' })],
  ])('不是剪裁造成的：%s → 照舊提示', (_name, stored) => {
    expect(graftOntoTrim(stored, base(), withNext('n7'))).toBeNull();
  });

  it.each([['被剪掉的範圍', 'n1'], ['被剪掉的分支', 'b1']])('本機新的一則接在%s：接不上，照舊提示', (_name, parent) => {
    expect(graftOntoTrim(trimmed(), base(), withNext(parent))).toBeNull();
  });

  // ── 剪裁留下的分支（ADR-0264、0302 修訂）──
  it('切到留下的分支、再說一句：目前位置與新的一則都接得上', () => {
    const local = base();
    local.messages.currentId = 'b5';
    expect(graftOntoTrim(trimmed(), base(), local)?.messages.currentId).toBe('b5');
    const result = graftOntoTrim(trimmed(), base(), withNext('b5'))!;
    expect(Object.keys(result.messages.messages).sort()).toEqual(['b5', 'n4', 'n5', 'n6', 'n7', 'u8']);
    expect(result.messages.messages.b5.childrenIds).toEqual(['u8']);
    expect(result.messages.currentId).toBe('u8');
  });

  it('目前就停在留下的分支、好幾層：整串都在，主線那邊的版本也在', () => {
    const deep = (messages: TreeHistory) => {
      messages.messages.b5.childrenIds = ['c6'];
      messages.messages.c6 = { id: 'c6', role: 'user', content: 'deeper', parentId: 'b5', childrenIds: ['c7'] };
      messages.messages.c7 = { id: 'c7', role: 'assistant', content: 'deepest', parentId: 'c6', childrenIds: [] };
    };
    const confirmed = base();
    deep(confirmed.messages);
    const local = structuredClone(confirmed);
    local.messages.currentId = 'c7';
    expect(Object.keys(graftOntoTrim(trimmed(deep), confirmed, local)!.messages.messages).sort())
      .toEqual(['b5', 'c6', 'c7', 'n4', 'n5', 'n6', 'n7']);
    const onBranch = structuredClone(confirmed);
    onBranch.messages.currentId = 'c7';
    const stored = trimmed(messages => { deep(messages); messages.currentId = 'c7'; });
    expect(graftOntoTrim(stored, onBranch, structuredClone(onBranch))!.messages.currentId).toBe('c7');
  });

  it('留下的分支本機又改過、或刪掉了：以這一頁的為準', () => {
    const edited = base();
    edited.messages.messages.b5.content = 'edited here';
    expect(graftOntoTrim(trimmed(), base(), edited)!.messages.messages.b5.content).toBe('edited here');
    const removed = base();
    delete removed.messages.messages.b5;
    removed.messages.messages.n4.childrenIds = ['n5'];
    const result = graftOntoTrim(trimmed(), base(), removed)!;
    expect(result.messages.messages.b5).toBeUndefined();
    expect(result.messages.messages.n4.childrenIds).toEqual(['n5']);
  });

  it.each([
    ['這一頁沒見過它（別的分頁重新產生過）', messages => {
      messages.messages.n6.childrenIds.push('x7');
      messages.messages.x7 = { id: 'x7', role: 'assistant', content: 'other tab', parentId: 'n6', childrenIds: [] };
    }],
    ['內容不同', messages => { messages.messages.b5.content = 'edited elsewhere'; }],
    ['掛在別則底下', messages => {
      messages.messages.b5.parentId = 'n6';
      messages.messages.n4.childrenIds = ['n5'];
      messages.messages.n6.childrenIds.push('b5');
    }],
    ['往上走不到留下的主幹（剪掉的分支卻還在）', messages => {
      messages.messages.b1 = { ...tree(fixture.before).messages.b1 };
    }],
  ] as [string, (messages: TreeHistory) => void][])('存檔多出來的一則%s：不是剪裁造成的，照舊提示', (_name, edit) => {
    expect(graftOntoTrim(trimmed(edit), base(), withNext('n7'))).toBeNull();
  });

  it('多出來的兩則互相指來指去：不會停不下來，照舊提示', () => {
    const loop = (messages: TreeHistory) => {
      messages.messages.l1 = { id: 'l1', role: 'user', content: 'a', parentId: 'l2', childrenIds: ['l2'] };
      messages.messages.l2 = { id: 'l2', role: 'user', content: 'b', parentId: 'l1', childrenIds: ['l1'] };
    };
    const confirmed = base();
    loop(confirmed.messages);
    expect(graftOntoTrim(trimmed(loop), confirmed, structuredClone(confirmed))).toBeNull();
  });

  it('停在剪掉的分支上：那一則已經不在存檔裡，照舊提示', () => {
    const local = base();
    local.messages.currentId = 'b1';
    expect(graftOntoTrim(trimmed(), base(), local)).toBeNull();
  });

  it('更新前剪過的存檔（只留主幹）：照樣接，沒有的分支不寫回去', () => {
    const stored = trimmed(messages => { delete messages.messages.b5; messages.messages.n4.childrenIds = ['n5']; });
    const { messages } = graftOntoTrim(stored, base(), withNext('n7'))!.messages;
    expect(Object.keys(messages).sort()).toEqual(['n4', 'n5', 'n6', 'n7', 'u8']);
    expect(messages.n4.childrenIds).toEqual(['n5']); // 不留切不過去的箭頭
  });

  it.each([
    ['接在被剪掉的一則、上一層沒記下它', 'n1'], // 正規化會補上，算改過被剪掉的那則
    ['上一層哪裡都沒有', 'gone'], // 樹不完整，要靠接不上就停
  ])('本機另有一則接不上（不是目前這則，%s）：不默默丟掉，照舊提示', (_name, parent) => {
    const local = withNext('n7');
    local.messages.messages.e2 = { id: 'e2', role: 'user', content: 'edited old turn', parentId: parent, childrenIds: [] };
    const before = structuredClone(local);
    expect(graftOntoTrim(trimmed(), base(), local)).toBeNull();
    expect(local).toEqual(before); // 正規化補上下層時不能改到畫面的狀態
  });

  it('本機改過被剪掉的一則：照舊提示', () => {
    const local = base();
    local.messages.messages.n2.content = 'edited here';
    expect(graftOntoTrim(trimmed(), base(), local)).toBeNull();
  });
});
