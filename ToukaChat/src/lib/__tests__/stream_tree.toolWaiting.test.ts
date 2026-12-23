/**
 * ADR-0353 PR 7b：小幫手的視窗在等人（`tool_waiting`）→ 那一步記下來，畫面與側欄才會說在等人。
 * 只給畫面看：不等了就整個欄位拿掉，存檔的內容才和後端一樣。
 */
import { describe, it, expect, vi, afterEach } from 'vitest';
import { fetchChatStream } from '../connections';
import { applyEventToTree, appendAssistantNode, hasPendingApproval, markGenerationFailed, markGenerationStopped } from '../stream_tree';
import type { TreeHistory } from '../tree_history';

const start = (id: string) => ({ type: 'tool_start', id, tool: 'local_terminal', args: { action: 'run' } });
const waits = (id: string, waiting: unknown = true) => ({ type: 'tool_waiting', id, waiting });

/** 照順序套事件；回傳那則回覆的步驟、是不是在等人，以及樹。 */
function after(...events: Record<string, unknown>[]) {
  const { tree, assistantMsgId: aid } = appendAssistantNode({ messages: {}, currentId: null });
  const done = events.reduce<TreeHistory>((now, event) => applyEventToTree(now, aid, event), tree);
  return { tree: done, aid, steps: done.messages[aid].steps!, pending: hasPendingApproval(done, aid) };
}

describe('tool_waiting', () => {
  it('在等人時記在那一步，側欄也算在等人', () => {
    const { steps, pending } = after(start('a'), start('b'), waits('b'));
    expect(steps.map(step => step.waitingAtHelper)).toEqual([undefined, true]);
    expect(steps[1].status).toBe('running');
    expect(pending).toBe(true);
  });

  it.each([
    ['不等了', waits('a', false)],
    ['看不懂的值', waits('a', 'yes')],
    ['有結果了', { type: 'tool_result', id: 'a', status: 'success', result: 'ok' }],
    ['出錯了', { type: 'error', id: 'a', message: 'x' }],
  ])('%s：欄位整個拿掉，不留 false', (_name, event) => {
    const { steps, pending } = after(start('a'), waits('a'), event);
    expect(steps[0]).not.toHaveProperty('waitingAtHelper');
    expect(pending).toBe(false);
  });

  it.each([['停止', markGenerationStopped], ['失敗', markGenerationFailed]])('這一輪%s：收不到後面的事件，自己拿掉', (_name, mark) => {
    const { tree, aid } = after(start('a'), waits('a'));
    const marked = mark(tree, aid);
    expect(marked.messages[aid].steps![0]).not.toHaveProperty('waitingAtHelper');
    expect(hasPendingApproval(marked, aid)).toBe(false);
  });

  it('不認得的編號、已經結束的步驟不動；Touka 重開後不知道結果的不算在等', () => {
    const result = { type: 'tool_result', id: 'a', status: 'success', result: 'ok' };
    expect(after(start('a'), waits('zz')).pending).toBe(false);
    expect(after(start('a'), result, waits('a')).steps[0]).not.toHaveProperty('waitingAtHelper');
    const { tree, aid } = after(start('a'), waits('a'));
    tree.messages[aid].steps![0].resultUnknown = true;
    expect(hasPendingApproval(tree, aid)).toBe(false);
  });
});

describe('事件真的到得了畫面（connections 的白名單）', () => {
  afterEach(() => vi.unstubAllGlobals());

  it('tool_waiting 不被丟掉', async () => {
    const body = `data: ${JSON.stringify(waits('a'))}\ndata: [DONE]\n`;
    vi.stubGlobal('fetch', vi.fn(async () => new Response(body, { status: 200, headers: { 'Content-Type': 'text/event-stream' } })));
    const events = await new Promise<unknown[]>((resolve, reject) => {
      const seen: unknown[] = [];
      void fetchChatStream(
        [{ role: 'user', content: 'hi' }],
        { provider: 'proxy', baseUrl: 'http://proxy.test', model: 'm', protocol: 'openai' },
        () => {}, () => resolve(seen), reject, (event) => seen.push(event),
      );
    });
    expect(events).toEqual([waits('a')]);
  });
});
