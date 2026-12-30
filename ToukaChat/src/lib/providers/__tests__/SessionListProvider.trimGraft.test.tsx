/**
 * 存檔被聊天側剪裁推進之後的保存（ADR-0302）：以剪過的存檔為底接上去、存一次，不跳提示；
 * 被心跳推進的也一樣（ADR-0393）；其他原因照舊提示。一般保存、收尾保存、「僅重試保存」用同一套接法。
 */
import React from 'react';
import { describe, it, expect, vi } from 'vitest';
import { renderHook, act } from '@testing-library/react';
import fixture from '../../../../../tests/fixtures/sliding_window_trim.json';
import { SessionListProvider, useSessionList } from '../SessionListProvider';
import { captureRequestScope, fetchTouka, isRequestScopeCurrent } from '@/lib/connections';
import { toast } from 'sonner';
import type { Session } from '@/lib/types';
import type { TreeHistory } from '@/lib/tree_history';

import { patched } from '@/test/patched';

vi.mock('@/lib/connections', () => ({
  getActiveProxyUrl: vi.fn(() => 'http://x'),
  fetchTouka: vi.fn(),
  captureRequestScope: vi.fn(() => ({ proxyOrigin: 'http://x', authenticatedPrincipalId: 'access:a', authEpoch: 1 })),
  isRequestScopeCurrent: vi.fn(() => true),
  subscribeCredentialScope: vi.fn(() => () => {}),
}));
vi.mock('@/lib/error_handler', () => ({
  logSSOTError: vi.fn(),
  getErrorMessage: vi.fn(async () => '對話儲存失敗'),
  errorMsg: vi.fn(() => '網路連線異常'),
}));
vi.mock('sonner', () => ({ toast: { error: vi.fn() } }));

const fetchToukaMock = vi.mocked(fetchTouka);
const json = (body: unknown) => ({ ok: true, status: 200, json: async () => body }) as unknown as Response;
const tree = (value: unknown): TreeHistory => structuredClone(value) as TreeHistory;
const session = (messages: TreeHistory, over: Partial<Session> = {}): Session => ({
  id: 's1', title: 'home', messages, updatedAt: 1, agent_id: null, project_id: null, auth_level: 'Manual',
  active_mcp_servers: [], active_skills: [], context_summary: 'old summary', ...over });
const trimmed = (edit: (messages: TreeHistory) => void = () => {}) => {
  const messages = tree(fixture.after);
  edit(messages);
  return session(messages, { context_summary: 'new summary' });
};
const snapshot = (stored: Session, revision: string) => json({ exists: true, revision,
  session: { ...stored, is_home: true, home_for_agent: null, last_activity_at: 1 } });
const persistence = (value: object) => json({ status: 'success', session_id: 's1', persistence: value });
const failed = () => persistence({ status: 'failed', error_code: 1301 });
const saved = (revision: string) => persistence({ status: 'saved', representation: 'full', revision });
const appendNext = (current: Readonly<Session>): Session => {
  const messages = structuredClone(current.messages) as TreeHistory;
  messages.messages.n7.childrenIds = [...messages.messages.n7.childrenIds, 'u8'];
  messages.messages.u8 = { id: 'u8', role: 'user', content: 'next', parentId: 'n7', childrenIds: [] };
  messages.currentId = 'u8';
  return { ...current, messages };
};
const posts = () => fetchToukaMock.mock.calls.filter(([, , options]) => options?.method === 'POST')
  .map(([, , options]) => JSON.parse(options!.body as string));

/** 依序回 POST 的結果；讀存檔一律回 `stored`。 */
function serve(stored: Session, ...results: Response[]) {
  fetchToukaMock.mockImplementation(async (_proxy, _path, options) =>
    options?.method === 'POST' ? results.shift()! : snapshot(stored, 'r3'));
}

/** 掛上 Provider，畫面這段對話先和存檔（版本 `revision`）核對過。 */
async function mount(confirmed: Session, revision: string) {
  vi.clearAllMocks();
  vi.mocked(captureRequestScope).mockReturnValue({ proxyOrigin: 'http://x', authenticatedPrincipalId: 'access:a', authEpoch: 1 });
  vi.mocked(isRequestScopeCurrent).mockReturnValue(true);
  fetchToukaMock.mockImplementation(async (_proxy, path) =>
    String(path).includes('snapshot=true') ? snapshot(confirmed, revision) : json([]));
  const rendered = renderHook(() => useSessionList(), { wrapper: ({ children }: { children: React.ReactNode }) =>
    <SessionListProvider>{children}</SessionListProvider> });
  await act(async () => {});
  await act(async () => { expect(await rendered.result.current.discoverSession('s1')).toBe('added'); });
  fetchToukaMock.mockClear();
  return rendered;
}

describe('剪裁之後的保存（ADR-0302）', () => {
  it('下一則因剪裁被擋：接在剪過的存檔上存一次，不跳提示，畫面換成剪過的樣子，留下的別的版本還在', async () => {
    const before = session(tree(fixture.before));
    const { result } = await mount(before, 'r2');
    serve(trimmed(), failed(), saved('r4'));
    await act(async () => { expect(await result.current.updateSession('s1', appendNext)).toMatchObject({ status: 'saved', revision: 'r4' }); });
    const grafted = patched(trimmed().messages, posts()[1]);
    expect(grafted).toMatchObject({ revision: 'r3', context_summary: 'new summary' });
    expect(Object.keys(grafted.messages.messages).sort()).toEqual(['b5', 'n4', 'n5', 'n6', 'n7', 'u8']);
    expect(Object.keys(result.current.getSession('s1')!.messages.messages).sort()).toEqual(['b5', 'n4', 'n5', 'n6', 'n7', 'u8']);
    expect(toast.error).not.toHaveBeenCalled();
  });

  it('收尾保存等不到、剪裁先剪了文字版：接上本機的富版，不跳提示', async () => {
    const confirmed = session(tree(fixture.before));
    delete confirmed.messages.messages.n7;
    confirmed.messages.messages.n6.childrenIds = [];
    confirmed.messages.currentId = 'n6';
    const { result } = await mount(confirmed, 'r0');
    const producer = result.current.beginProducer('s1')!;
    serve(trimmed(messages => { delete messages.messages.n7.steps; }), failed(), saved('r4'));
    await act(async () => {
      expect(await result.current.completeProducer(producer, current => ({ ...current, messages: tree(fixture.before) }),
        { status: 'saved', representation: 'text', revision: 'r1' })).toMatchObject({ status: 'saved' });
    });
    const first = posts()[0];
    const grafted = patched(trimmed(messages => { delete messages.messages.n7.steps; }).messages, posts()[1]);
    expect(first.revision).toBe('r1');
    expect(grafted.messages.messages.n7.steps).toEqual([{ tool: 'x' }]);
    expect(grafted.messages.messages.n0).toBeUndefined();
    expect(toast.error).not.toHaveBeenCalled();
  });

  // 頁面在心跳之前就開著、還沒讀到它寫的：你的下一句照樣存得進去
  const beaten = (edit: (messages: TreeHistory) => void = () => {}) => {
    const messages = tree(fixture.before);
    messages.messages.n7.childrenIds = ['h8'];
    messages.messages.h8 = { id: 'h8', role: 'user', name: 'System', content: 'go on', parentId: 'n7', childrenIds: ['h9'] };
    messages.messages.h9 = { id: 'h9', role: 'assistant', content: 'noted', parentId: 'h8', childrenIds: [] };
    messages.currentId = 'h9';
    edit(messages);
    return session(messages);
  };

  it('心跳先寫了提示和回覆：你的下一句接在後面存好，不跳提示；接著再送也存得進去', async () => {
    const { result } = await mount(session(tree(fixture.before)), 'r2');
    serve(beaten(), failed(), saved('r4'), saved('r5'));
    await act(async () => { expect(await result.current.updateSession('s1', appendNext)).toMatchObject({ status: 'saved', revision: 'r4' }); });
    const grafted = patched(beaten().messages, posts()[1]);
    expect(grafted.revision).toBe('r3');
    expect(grafted.messages.messages.u8.parentId).toBe('h9');
    expect((result.current.getSession('s1')!.messages as TreeHistory).messages.h9.content).toBe('noted');
    await act(async () => { expect(await result.current.updateSession('s1', current => ({ ...current, title: 'renamed' }))).toMatchObject({ status: 'saved' }); });
    expect(posts()[2].revision).toBe('r4');
    expect(toast.error).not.toHaveBeenCalled();
  });

  it('頁面讀過提示之後，心跳才開技能（還沒寫回覆）：下一句照樣存好', async () => {
    const { result } = await mount(session(tree(fixture.before)), 'r2');
    serve({ ...session(tree(fixture.before)), active_skills: ['draw'] }, failed(), saved('r4'));
    await act(async () => { expect(await result.current.updateSession('s1', appendNext)).toMatchObject({ status: 'saved', revision: 'r4' }); });
    expect(posts()[1]).toMatchObject({ revision: 'r3', active_skills: ['draw'] });
    expect(toast.error).not.toHaveBeenCalled();
  });

  it('心跳還開了技能、連上 MCP 伺服器：下一句照樣存好，兩樣都留著', async () => {
    const { result } = await mount(session(tree(fixture.before)), 'r2');
    const opened = { active_skills: ['draw'], active_mcp_servers: ['notes'] };
    serve({ ...beaten(), ...opened }, failed(), saved('r4'));
    await act(async () => { expect(await result.current.updateSession('s1', appendNext)).toMatchObject({ status: 'saved', revision: 'r4' }); });
    expect(patched(beaten().messages, posts()[1]).messages.messages.u8.parentId).toBe('h9');
    expect(result.current.getSession('s1')).toMatchObject(opened);
    expect(posts()[1]).toMatchObject(opened);
    expect(toast.error).not.toHaveBeenCalled();
  });

  // 剛開的頁面：清單給的對話沒有版本，第一次存之前才核對
  async function mountListed(listed: Session) {
    vi.clearAllMocks();
    fetchToukaMock.mockImplementation(async () => json([listed]));
    const rendered = renderHook(() => useSessionList(), { wrapper: ({ children }: { children: React.ReactNode }) =>
      <SessionListProvider>{children}</SessionListProvider> });
    await act(async () => {});
    expect(rendered.result.current.getSession(listed.id)).toBeDefined();
    fetchToukaMock.mockClear();
    return rendered;
  }

  it('打開頁面之後還沒存過、心跳先寫了：第一句也接在後面存好', async () => {
    const { result } = await mountListed(session(tree(fixture.before)));
    serve(beaten(), saved('r4'));
    await act(async () => { expect(await result.current.updateSession('s1', appendNext)).toMatchObject({ status: 'saved', revision: 'r4' }); });
    const grafted = patched(beaten().messages, posts()[0]);
    expect(grafted.revision).toBe('r3');
    expect(grafted.messages.messages.u8.parentId).toBe('h9');
    expect(toast.error).not.toHaveBeenCalled();
  });

  it('打開頁面之後還沒存過、別處說了話：照舊提示，什麼都不送', async () => {
    const { result } = await mountListed(session(tree(fixture.before)));
    serve(beaten(messages => { delete messages.messages.h8.name; }));
    await act(async () => { expect(await result.current.updateSession('s1', appendNext)).toMatchObject({ status: 'failed' }); });
    expect(posts()).toHaveLength(0);
    expect(toast.error).toHaveBeenCalled();
  });

  it('匯入的碰上同一個編號：不當成剪過的接上，什麼都不送', async () => {
    const { result } = await mountListed(session(tree(fixture.before), { id: 'other' }));
    serve(trimmed());
    await act(async () => { expect(await result.current.syncSession(session(tree(fixture.before)))).toMatchObject({ status: 'failed' }); });
    expect(posts()).toHaveLength(0);
  });

  it('接上去又被擋：只再試那一次，照舊提示', async () => {
    const { result } = await mount(session(tree(fixture.before)), 'r2');
    serve(beaten(), failed(), failed(), saved('r4'));
    await act(async () => { expect(await result.current.updateSession('s1', appendNext)).toMatchObject({ status: 'failed' }); });
    expect(posts()).toHaveLength(2);
    expect(toast.error).toHaveBeenCalled();
  });

  it('不是剪裁也不是系統寫的（例如別處說了話）：照舊提示，只送一次', async () => {
    const before = session(tree(fixture.before));
    const { result } = await mount(before, 'r2');
    serve(trimmed(messages => {
      messages.messages.n7.childrenIds = ['h8'];
      messages.messages.h8 = { id: 'h8', role: 'user', content: 'said elsewhere', parentId: 'n7', childrenIds: [] };
      messages.currentId = 'h8';
    }), failed(), saved('r4'));
    await act(async () => { expect(await result.current.updateSession('s1', appendNext)).toMatchObject({ status: 'failed' }); });
    expect(posts()).toHaveLength(1);
    expect(toast.error).toHaveBeenCalled();
  });

  it('「僅重試保存」也接在剪過的存檔上，不把剪掉的寫回去', async () => {
    const before = session(tree(fixture.before));
    const { result } = await mount(before, 'r2');
    fetchToukaMock.mockImplementation(async () => { throw new Error('network'); });
    await act(async () => { expect(await result.current.updateSession('s1', appendNext)).toMatchObject({ status: 'unknown' }); });
    serve(trimmed(), saved('r4'));
    await act(async () => { expect(await result.current.recheckSession('s1')).toMatchObject({ status: 'failed' }); });
    await act(async () => { expect(await result.current.retrySaveSession('s1')).toMatchObject({ status: 'saved' }); });
    const lost = posts()[0];
    const retried = patched(trimmed().messages, posts()[1]);
    expect(lost.revision).toBe('r2');
    expect(retried.revision).toBe('r3');
    expect(Object.keys(retried.messages.messages).sort()).toEqual(['b5', 'n4', 'n5', 'n6', 'n7', 'u8']);
  });
});
