/**
 * 被 Touka 重開打斷的那一輪（ADR-0364）與「繼續」（ADR-0367）：標示在那則上方、列出結果不明的步驟；
 * 按鈕只在能繼續、而且現在能按時出現（送出中、群聊、舊家都沒有）；提示那則畫成一行小字。
 */
import { describe, it, expect, vi } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import React from 'react';
import { MessageItem } from '../MessageItem';
import type { MessageNode, TreeHistory } from '@/lib/tree_history';

vi.mock('next/image', () => ({ default: () => null }));

const node = (id: string, role: MessageNode['role'], parentId: string | null, extra: Partial<MessageNode> = {}): MessageNode => ({
  id, role, parentId, childrenIds: [], content: `${id} text`, ...extra,
});

function cutTree(): TreeHistory {
  const reply = node('a', 'assistant', 'u', {
    interrupted: true, generationFailed: true,
    steps: [
      { id: 's1', tool: 'read', args: {}, status: 'success' },
      { id: 's2', tool: 'exec_command', args: {}, status: 'running', resultUnknown: true },
      // 重開時還在等核准（ADR-0364）：沒有執行，不能說成「可能做了」，也不能畫成能按的卡（帶著畫面的核准資料也一樣）
      { id: 's3', tool: 'write_file', args: {}, status: 'awaiting_approval', notRun: true, approval: { execId: 'e3', timeout: 300 } },
    ],
  });
  return { messages: { u: node('u', 'user', null, { childrenIds: ['a'] }), a: reply }, currentId: 'a' };
}

function withPrompt(): TreeHistory {
  const tree = cutTree();
  tree.messages.a = { ...tree.messages.a, childrenIds: ['p'] };
  tree.messages.p = node('p', 'user', 'a', { name: 'System', origin: 'continue' });
  return { ...tree, currentId: 'p' };
}

function renderItem(history: TreeHistory, id: string, props: Partial<React.ComponentProps<typeof MessageItem>> = {}) {
  const handleContinue = vi.fn();
  render(
    <MessageItem
      msg={history.messages[id]} history={history} isSending={false} isIDE={false}
      editingMessageId={null} setEditingMessageId={vi.fn()} editValue="" setEditValue={vi.fn()}
      handleCopy={vi.fn()} handleEditMessage={vi.fn()} openedWith={{ current: '' }}
      handleDeleteMessage={vi.fn()} handleRegenerate={vi.fn()} handleSwitchMessage={vi.fn()}
      handleApplyCode={vi.fn().mockResolvedValue(true)} handleContinue={handleContinue} {...props}
    />,
  );
  return handleContinue;
}

describe('InterruptedTurnNotice', () => {
  it('marks the interrupted reply and lists only the steps whose result is unknown', () => {
    renderItem(cutTree(), 'a');
    const notice = screen.getByRole('status');
    expect(notice).toHaveTextContent('Touka 重開，這一輪做到一半');
    expect(notice).toHaveTextContent('exec_command');
    expect(notice).not.toHaveTextContent('read');
    expect(notice).toHaveTextContent('也可以直接打字');
    expect(screen.queryByRole('alert')).toBeNull(); // 不再另外標「回覆失敗」
  });

  // 系統結束的（ADR-0372）：寫明原因；花費上限另寫金額
  const ended = (endedBy: string, progress?: MessageNode['progress']) => {
    const tree = cutTree();
    tree.messages.a = { ...tree.messages.a, endedBy, progress };
    return tree;
  };

  it.each([
    ['turn_time_limit', '這一輪已經跑了 12 小時'],
    ['turn_spend_cap', '這一輪的花費到了上限'],
    ['turn_buffer_full', '這一輪的內容太多'],
    ['turn_signed_out', '帳號登入失效、權限變了，或靈魂換了主人'],
    ['turn_provider_busy', '廠商一直忙線，先停在這裡'],
    ['turn_provider_quota', '廠商的額度用完了，先停在這裡'],
    ['something_newer', 'Touka 重開，這一輪做到一半'],
  ])('says why the turn ended (%s) and can still be continued', (endedBy, heading) => {
    renderItem(ended(endedBy), 'a');
    const notice = screen.getByText(new RegExp(heading)).parentElement as HTMLElement;
    expect(notice).toHaveTextContent('exec_command');
    expect(notice).not.toHaveTextContent('上限是');
    expect(screen.getByRole('button', { name: '繼續' })).toBeInTheDocument();
  });

  it('writes the amount for the spending limit, and says so when the price is an estimate', () => {
    const spend = (estimated: boolean) => ({ turn_spend: { kind: 'turn_spend', cost: 5.031, cap: 5, estimated } });
    renderItem(ended('turn_spend_cap', spend(false)), 'a');
    expect(screen.getByText('這一輪花了 $5.03，上限是 $5.00。')).toBeInTheDocument();
    expect(screen.queryByText(/價格是估的/)).toBeNull();
    cleanup();
    renderItem(ended('turn_spend_cap', spend(true)), 'a');
    expect(screen.getByText(/價格是估的.*model_pricing\.json/)).toBeInTheDocument();
    cleanup();
    renderItem(ended('turn_time_limit', spend(true)), 'a'); // 別的原因不寫金額
    expect(screen.queryByText(/上限是/)).toBeNull();
  });

  it('shows the reason but no button in a group chat or where continuing is not offered (incognito)', () => {
    renderItem(ended('turn_spend_cap'), 'a', { groupChat: true });
    expect(screen.getByText(/花費到了上限/)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '繼續' })).toBeNull();
    cleanup();
    renderItem(ended('turn_spend_cap'), 'a', { handleContinue: undefined });
    expect(screen.getByText(/花費到了上限/)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '繼續' })).toBeNull();
  });

  it('does not list a step that was still waiting for approval, and shows no card for it', () => {
    renderItem(cutTree(), 'a');
    expect(screen.getByRole('status')).not.toHaveTextContent('write_file');
    expect(screen.getByText(/沒有執行/)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /批准/ })).toBeNull();
    expect(screen.queryByRole('button', { name: /拒絕/ })).toBeNull();
    expect(screen.queryByText(/等待審批/)).toBeNull();
  });

  it('continues from the interrupted reply', () => {
    const handleContinue = renderItem(cutTree(), 'a');
    fireEvent.click(screen.getByRole('button', { name: '繼續' }));
    expect(handleContinue).toHaveBeenCalledWith('a');
  });

  it.each([
    ['while sending', { isSending: true }],
    ['in a group chat', { groupChat: true }],
    ['in a read-only former home', { readOnly: true }],
  ])('has no button %s', (_label, props) => {
    renderItem(cutTree(), 'a', props);
    expect(screen.getByRole('status')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '繼續' })).toBeNull();
  });

  it('has no button and no typing hint once something follows the reply', () => {
    renderItem(withPrompt(), 'a');
    expect(screen.getByRole('status')).toHaveTextContent('Touka 重開，這一輪做到一半');
    expect(screen.queryByRole('button', { name: '繼續' })).toBeNull();
    expect(screen.getByRole('status')).not.toHaveTextContent('也可以直接打字');
  });

  it('draws the prompt as a small line without editing, and offers a retry while it is dangling', () => {
    const handleContinue = renderItem(withPrompt(), 'p');
    expect(screen.getByText('已按「繼續」')).toBeInTheDocument();
    expect(screen.queryByText('p text')).toBeNull();
    expect(screen.queryByTitle('編輯')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '繼續' }));
    expect(handleContinue).toHaveBeenCalledWith('p');
  });

  it('lets you switch branches from the prompt when you typed under the interrupted reply as well', () => {
    const tree = withPrompt();
    tree.messages.a = { ...tree.messages.a, childrenIds: ['p', 't'] };
    tree.messages.t = node('t', 'user', 'a');
    const handleSwitchMessage = vi.fn();
    renderItem(tree, 'p', { handleSwitchMessage });
    expect(screen.getByText('1/2')).toBeInTheDocument();
    fireEvent.click(screen.getByTitle('下一個分支'));
    expect(handleSwitchMessage).toHaveBeenCalledWith('t');
  });

  it('has no branch switcher on the prompt when it is the only one', () => {
    renderItem(withPrompt(), 'p');
    expect(screen.queryByTitle('下一個分支')).toBeNull();
  });

  it('offers no retry once the continued turn has a reply', () => {
    const tree = withPrompt();
    tree.messages.p = { ...tree.messages.p, childrenIds: ['r'] };
    tree.messages.r = node('r', 'assistant', 'p');
    renderItem({ ...tree, currentId: 'r' }, 'p');
    expect(screen.getByText('已按「繼續」')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '繼續' })).toBeNull();
  });
});
