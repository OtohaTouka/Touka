/** 靈魂拿出來看的是哪一張：沒有先問人，所以工具收成一行時也看得到，展開看得到那張照片。 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import '@/lib/i18n';
import { SubagentSessionContext } from '../RunningSubagentsContext';
import { ToolGroupRow } from '../ToolGroupRow';
import type { ToolStep } from '@/lib/tree_history';

const send = vi.hoisted(() => vi.fn());
vi.mock('@/hooks/useSessionResource', () => ({ sendToSession: send }));

const result = [
  '全文共 90 字，分 1 段，這是第 1 段（第 1–90 字）。', '時間是當時記下的。', '<historical_data source="ui">',
  '(2026-10-03 12:00 Asia/Taipei) [使用者] [ui] 對話「去年夏天」', '我家的貓', '〔abc｜圖片 1：cat.png〕',
  "'cat.png' is an image (image/png, 1 KB). You can see it during this reply only.", '</historical_data>', '這是最後一段。',
].join('\n');
const look: ToolStep = {
  id: 'c1', tool: 'memory_tools', status: 'success', result,
  args: { action: 'conversations', message_ref: 'abc123', photo: true },
};
const read: ToolStep = { id: 'c2', tool: 'read', status: 'success', result: 'ok', args: { path: 'a.txt' } };
const group = (...steps: ToolStep[]) => render(
  <SubagentSessionContext.Provider value="s1"><ToolGroupRow steps={steps} /></SubagentSessionContext.Provider>,
);
const FROM = /看了一張以前的照片：2026-10-03 12:00，對話「去年夏天」/;

beforeEach(() => {
  send.mockReset();
  send.mockResolvedValue({ ok: true, blob: async () => new Blob(['x']) });
  URL.createObjectURL = vi.fn(() => 'blob:photo');
  URL.revokeObjectURL = vi.fn();
});

describe('OldPhoto', () => {
  it('stays in sight while the group is folded, and shows the photo once opened', async () => {
    const { unmount } = group(look, read);
    expect(screen.getAllByRole('button')[0]).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByText(/a\.txt/)).toBeNull(); // 其他步驟照舊收著
    expect(send).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText(FROM));
    expect((await screen.findByAltText('靈魂拿出來看的那張照片')).getAttribute('src')).toBe('blob:photo');
    expect(send).toHaveBeenCalledWith('s1', 'photos/abc123', { cache: 'no-store' });
    unmount();
    expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:photo');
  });

  it('shows no photo when the soul was not given one', () => {
    const refused = '{"error_class": "validation_error", "message": "The photo is image/gif", "reason": "photo_not_shown"}';
    group({ ...look, status: 'error', result: refused });
    fireEvent.click(screen.getByText(/看以前的照片/)); // 有失敗的步驟：這一組自己打開
    expect(screen.getByText('The photo is image/gif')).toBeInTheDocument();
    expect(send).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText(/已調用 1 個工具/)); // 沒看成就不用留在外面
    expect(screen.queryByText(/看以前的照片/)).toBeNull();
  });

  it('says so when the photo cannot be read, and leaves other memory steps alone', async () => {
    send.mockResolvedValue({ ok: false, status: 404 });
    group(look);
    fireEvent.click(screen.getByText(FROM));
    await waitFor(() => expect(screen.getByText('這張照片現在讀不到。')).toBeInTheDocument());
    group({ ...look, id: 'c3', args: { action: 'conversations', message_ref: 'abc123' } });
    expect(screen.getAllByText(FROM)).toHaveLength(1);
  });
});
