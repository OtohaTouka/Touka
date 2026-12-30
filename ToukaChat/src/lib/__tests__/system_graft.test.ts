import { describe, expect, it } from 'vitest';
import type { Session } from '@/lib/types';
import type { MessageNode, TreeHistory } from '@/lib/tree_history';
import { graftOverSystem, someoneSpoke } from '../system_graft';

type Line = [id: string, role: MessageNode['role'], extra?: Partial<MessageNode>];
/** 一條線：每一則接在前一則下面；目前位置是最後一則。 */
function line(...rows: Line[]): Session {
  const messages: Record<string, MessageNode> = {};
  rows.forEach(([id, role, extra], index) => {
    const above = rows[index - 1]?.[0] ?? null;
    messages[id] = { id, role, content: `said ${id}`, parentId: above, childrenIds: [], ...extra };
    const parent = messages[id].parentId;
    if (parent) messages[parent].childrenIds.push(id);
  });
  return { id: 's', title: 'chat', updatedAt: 1, messages: { messages, currentId: rows[rows.length - 1][0] } };
}
const TALK: Line[] = [['u1', 'user'], ['a1', 'assistant'], ['u2', 'user'], ['a2', 'assistant']];
const WAKE: Line = ['wake', 'user', { content: '【目前系統時間：2026-12-29 14:00:00 (週二)】\n\ncheck' }];
const NUDGE: Line = ['nudge', 'user', { name: 'System' }];
const base = () => line(...TALK);
const mine = (parent = 'a2', extra: Partial<MessageNode> = {}): Session => {
  const local = line(...TALK, ['mine', 'user', { parentId: parent, ...extra }]);
  return local;
};
const path = (session: Session | null) => {
  const { messages, currentId } = session!.messages as TreeHistory;
  const ids: string[] = [];
  for (let id = currentId; id; id = messages[id].parentId) ids.unshift(id);
  return ids;
};
const messagesOf = (session: Session | null) => (session!.messages as TreeHistory).messages;

describe('graftOverSystem（ADR-0393）', () => {
  it.each<[string, Line[], string[]]>([
    ['提示接在最後', [...TALK, WAKE], ['u1', 'a1', 'u2', 'a2', 'wake', 'mine']],
    ['提示和回覆都寫了、又補了一次提示', [...TALK, WAKE, ['r1', 'assistant'], NUDGE, ['r2', 'assistant']],
      ['u1', 'a1', 'u2', 'a2', 'wake', 'r1', 'nudge', 'r2', 'mine']],
    ['靈魂做到的插在中間', [['u1', 'user'], ['a1', 'assistant'], WAKE, ['r1', 'assistant'], ['u2', 'user'], ['a2', 'assistant']],
      ['u1', 'a1', 'wake', 'r1', 'u2', 'a2', 'mine']],
    ['中間和最後都有', [['u1', 'user'], ['a1', 'assistant'], WAKE, ['r1', 'assistant'], ['u2', 'user'], ['a2', 'assistant'], NUDGE],
      ['u1', 'a1', 'wake', 'r1', 'u2', 'a2', 'nudge', 'mine']],
  ])('%s：你那句接在存檔的最後', (_name, rows, expected) => {
    const [stored, local] = [line(...rows), mine()];
    const before = structuredClone([stored, local]);
    const result = graftOverSystem(stored, base(), local);
    expect(path(result)).toEqual(expected);
    expect(messagesOf(result).mine).toMatchObject({ content: 'said mine', childrenIds: [] });
    expect(messagesOf(result)[expected[expected.length - 2]].childrenIds).toContain('mine');
    expect([stored, local]).toEqual(before); // 傳進來的兩棵樹都沒有動到
  });

  it('改較早的訊息：接在原來的地方，心跳寫的留在另一支', () => {
    const result = graftOverSystem(line(...TALK, WAKE, ['r1', 'assistant']), base(), mine('a1'));
    expect(path(result)).toEqual(['u1', 'a1', 'mine']);
    expect(messagesOf(result).a1.childrenIds).toEqual(['u2', 'mine']);
    expect(messagesOf(result).r1.parentId).toBe('wake');
  });

  it('重新產生：目前位置放回那句話，心跳寫的還在', () => {
    const local = base();
    (local.messages as TreeHistory).currentId = 'u2';
    const result = graftOverSystem(line(...TALK, WAKE), base(), local);
    expect(path(result)).toEqual(['u1', 'a1', 'u2']);
    expect(messagesOf(result).wake.parentId).toBe('a2');
  });

  it('第一句話就碰上：空的對話也接得上', () => {
    const empty = { ...base(), messages: { messages: {}, currentId: null } } as Session;
    expect(path(graftOverSystem(line(WAKE), empty, line(['mine', 'user'])))).toEqual(['wake', 'mine']);
  });

  it('回覆收尾碰上提示：不搬，回覆要留在它的問題下面', () => {
    const asked = line(['u1', 'user'], ['a1', 'assistant'], ['u2', 'user']);
    expect(graftOverSystem(line(['u1', 'user'], ['a1', 'assistant'], ['u2', 'user'], WAKE), asked, base())).toBeNull();
  });

  it('回覆收尾碰上做到的插在它的問題前面：問題還是存檔的最後一則，照樣存得進去', () => {
    const asked = line(['u1', 'user'], ['a1', 'assistant'], ['u2', 'user']);
    const put = line(['u1', 'user'], ['a1', 'assistant'], WAKE, ['r1', 'assistant'], ['u2', 'user']);
    const result = graftOverSystem(put, asked, base());
    expect(path(result)).toEqual(['u1', 'a1', 'wake', 'r1', 'u2', 'a2']);
    expect(messagesOf(result).u2.childrenIds).toEqual(['a2']);
  });

  const stored = (edit: (nodes: Record<string, MessageNode>, session: Session) => void): Session => {
    const session = line(...TALK, WAKE, ['r1', 'assistant']);
    edit(messagesOf(session), session);
    return session;
  };
  const OPEN = { active_skills: ['draw'], active_mcp_servers: ['notes'] };
  it.each<[string, Partial<Session>, Partial<Session>, Partial<Session>]>([
    ['多開了技能', { active_skills: ['draw', 'cook'] }, {}, { active_skills: ['draw', 'cook'] }],
    ['多連了 MCP 伺服器', { active_mcp_servers: ['notes', 'maps'] }, {}, { active_mcp_servers: ['notes', 'maps'] }],
    ['多開了技能，這一頁自己關掉一個又開了同一個', { active_skills: ['draw', 'cook'] }, { active_skills: ['cook'] }, { active_skills: ['cook'] }],
    ['多開了技能，這一頁自己也開了別的', { active_skills: ['draw', 'cook'] }, { active_skills: ['draw', 'sing'] }, { active_skills: ['draw', 'sing', 'cook'] }],
  ])('心跳%s：你那句照樣接上，兩邊開的都留著', (_name, theirs, ours, expected) => {
    const result = graftOverSystem(stored((_nodes, session) => Object.assign(session, OPEN, theirs)),
      { ...base(), ...OPEN }, { ...mine(), ...OPEN, ...ours });
    expect(path(result).at(-1)).toBe('mine');
    expect(result).toMatchObject({ ...OPEN, ...expected });
  });

  it('頁面已經讀到提示，之後心跳才開技能：一則都沒多，你那句也接得上；什麼都沒多就不是它的事', () => {
    const result = graftOverSystem({ ...base(), active_skills: ['cook'] }, base(), mine());
    expect(path(result)).toEqual(['u1', 'a1', 'u2', 'a2', 'mine']);
    expect(result?.active_skills).toEqual(['cook']);
    expect(graftOverSystem(base(), base(), mine())).toBeNull();
  });

  it.each<[string, Partial<Session>]>([
    ['少了一個技能', { active_skills: [] }],
    ['換成別的技能', { active_skills: ['cook'] }],
    ['換掉一個又多一個', { active_skills: ['cook', 'sing'] }],
    ['斷開 MCP 伺服器', { active_mcp_servers: [] }],
    ['多開了技能，模式也變了', { active_skills: ['draw', 'cook'], auth_level: 'YOLO' }],
  ])('%s：照舊不接', (_name, theirs) => {
    const before = { ...base(), ...OPEN, auth_level: 'Manual' as const };
    const other = stored((_nodes, session) => Object.assign(session, OPEN, { auth_level: 'Manual' }, theirs));
    expect(graftOverSystem(other, before, { ...mine(), ...OPEN, auth_level: 'Manual' })).toBeNull();
  });

  it.each<[string, Session]>([
    ['多出來的是別人說的話', stored(nodes => { nodes.wake.content = 'hello from elsewhere'; })],
    ['多出來的是「繼續」', stored(nodes => { Object.assign(nodes.wake, { content: 'go on', name: 'System', origin: 'continue' }); })],
    ['多出來的回覆不是回提示的', stored(nodes => { nodes.r1.parentId = 'a2'; nodes.wake.childrenIds = []; })],
    ['原本的內容被改過', stored(nodes => { nodes.u1.content = 'edited'; })],
    ['少了一則', stored(nodes => { delete nodes.a1; })],
    ['原本的順序變了', stored(nodes => { nodes.u2.parentId = null; })],
    ['沒有多出什麼', base()],
    ['標題也改了', stored((_nodes, session) => { session.title = 'renamed'; })],
    ['讀不懂的樹', stored((_nodes, session) => { (session.messages as TreeHistory).messages = null as never; })],
  ])('%s：不接', (_name, other) => {
    expect(graftOverSystem(stored(() => {}), base(), mine())).not.toBeNull(); // 沒動的那份接得上
    expect(graftOverSystem(other, base(), mine())).toBeNull();
  });

  it.each<[string, (nodes: Record<string, MessageNode>, tree: TreeHistory) => void]>([
    ['改了一則的內容', nodes => { nodes.a2.content = 'fixed by hand'; }],
    ['刪了一則', (nodes, tree) => { delete nodes.a2; nodes.u2.childrenIds = []; tree.currentId = 'u2'; }],
    ['切換到別的版本', (_nodes, tree) => { tree.currentId = 'a1'; }],
    ['什麼都沒改', () => {}],
  ])('這一頁%s：不接', (_name, edit) => {
    const local = base();
    edit(messagesOf(local), local.messages as TreeHistory);
    expect(graftOverSystem(stored(() => {}), base(), local)).toBeNull();
  });

  it('這一頁改過內容又說了一句：不接，改的那則才不會不見', () => {
    const local = mine();
    messagesOf(local).a2.content = 'fixed by hand';
    expect(graftOverSystem(stored(() => {}), base(), local)).toBeNull();
  });
});

describe('someoneSpoke（ADR-0390：刪除前，這一頁還沒讀到的有沒有人說的話）', () => {
  const nudged = () => line(...TALK, WAKE, ['r1', 'assistant'], NUDGE, ['r2', 'assistant']);
  const changed = (edit: (nodes: Record<string, MessageNode>, session: Session) => void): Session => {
    const session = nudged();
    edit(messagesOf(session), session);
    return session;
  };
  it.each<[string, Session]>([
    ['什麼都沒多', base()],
    ['心跳的提示和回覆', nudged()],
    ['心跳開了技能、換了標題', changed((_nodes, session) => Object.assign(session, { active_skills: ['draw'], title: 'renamed' }))],
    ['較早的被剪掉', line(['u2', 'user'], ['a2', 'assistant'], WAKE, ['r1', 'assistant'])],
    ['沒有寫靈魂和寫成 null 一樣', { ...nudged(), agent_id: null }],
  ])('%s：沒有', (_name, stored) => {
    expect(someoneSpoke(stored, base())).toBe(false);
  });

  it.each<[string, Session]>([
    ['別人說了話', line(...TALK, ['theirs', 'user'], ['r1', 'assistant'])],
    ['接在心跳後面說的', line(...TALK, WAKE, ['r1', 'assistant'], ['theirs', 'user'])],
    ['按了「繼續」', line(...TALK, ['go', 'user', { name: 'System', origin: 'continue' }])],
    ['問過的那則有了回覆', line(...TALK, ['late', 'assistant', { parentId: 'u2' }])],
    ['改了一則的內容', changed(nodes => { nodes.a2.content = 'fixed by hand'; })],
    ['換了靈魂', { ...nudged(), agent_id: 'Other' }],
    ['讀不懂的樹', changed((_nodes, session) => { (session.messages as TreeHistory).messages = null as never; })],
  ])('%s：有', (_name, stored) => {
    expect(someoneSpoke(stored, base())).toBe(true);
  });

  const asked = (text: string): Partial<MessageNode> => ({ ...WAKE[2], content: `${WAKE[2]!.content}${text}` });
  /** 重新產生的那則回覆，途中有這一步。 */
  const redone = (step: object) => line(...TALK, WAKE, ['r1', 'assistant'], ['r2', 'assistant', { parentId: 'wake', steps: [{ id: 't1', tool: 'read_file', args: {}, status: 'success', ...step }] as never }]);
  it.each<[string, Session]>([
    ['回覆被改寫', line(...TALK, WAKE, ['r1', 'assistant', { content: 'my own words', replacedContent: 'said r1' }])],
    ['本來沒有字的回覆被寫了字', line(...TALK, WAKE, ['r1', 'assistant', { content: 'my own words', replacedContent: '' }])],
    ['途中插了話', line(...TALK, WAKE, ['r1', 'assistant', { interjections: [{ id: 'i1', text: 'call mom', status: 'delivered' }] as never }])],
    ['重新產生時它問了問題，人打字回答', redone({ tool: 'ask_user', result: '[{"question": "?", "answer": ["call mom"]}]' })],
    ['重新產生時填了外部工具要的表單', redone({ tool: 'e2e__ask_form', interaction: { execId: 'x', kind: 'elicitation_form', message: '?', schema: {}, decision: 'accepted' } })],
    ['提示被改過重送，開頭沒變', line(...TALK, WAKE, ['r1', 'assistant'], ['again', 'user', { parentId: 'a2', ...asked(' and call mom') }], ['r2', 'assistant'])],
    ['人說的那幾則已經被剪掉，這一頁看過的一則都不剩', line(WAKE, ['r1', 'assistant'])],
  ])('這一頁還沒讀到的心跳那幾則裡有人的字（%s）：也算有', (_name, stored) => {
    expect(someoneSpoke(stored, base())).toBe(true);
  });

  it('心跳寫的重新產生過、寫了兩次，或這一頁還沒有任何內容：沒有', () => {
    const twice = line(...TALK, WAKE, ['r1', 'assistant', { interjections: [] }], ['r2', 'assistant', { parentId: 'wake' }], ['wake2', 'user', asked('')], ['r3', 'assistant']);
    expect(someoneSpoke(twice, base())).toBe(false);
    expect(someoneSpoke(redone({ approval: { decision: 'approved' } }), base())).toBe(false); // 核准卡沒有地方寫字
    const besides = line(['u1', 'user'], ['a1', 'assistant'], ['old', 'user'], [WAKE[0], 'user', { ...WAKE[2], parentId: 'a1' }], ['r1', 'assistant']);
    expect(someoneSpoke(besides, line(['u1', 'user'], ['a1', 'assistant'], ['old', 'user']))).toBe(false); // 接在你改過重送的那一處
    const late = line(...TALK, WAKE, ['wake2', 'user', asked('')], ['r1', 'assistant', { parentId: 'wake' }]);
    expect(someoneSpoke(late, base())).toBe(false); // 第一次的回覆晚到，和第二次的提示同一處
    expect(someoneSpoke(line(WAKE, ['r1', 'assistant']), { ...base(), messages: { messages: {}, currentId: null } })).toBe(false);
  });

  it.each(['wake', 'r1'])('這一頁已經讀過的心跳提示或回覆（%s）被改了內容：也算有', id => {
    expect(someoneSpoke(nudged(), nudged())).toBe(false);
    expect(someoneSpoke(changed(nodes => { nodes[id].content += ' (fixed by hand)'; }), nudged())).toBe(true);
  });
});
