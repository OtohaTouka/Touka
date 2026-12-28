/**
 * 沒走完的也留下：沒送達的插話、改過的回覆原本寫的（給畫面看，不會自動送給模型）。
 */
import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { buildApiHistory } from '@/lib/chat/buildApiMessage';
import { withInterjectionNotes } from '@/lib/chat/interjections';
import { formatToOpenWebUI } from '@/lib/export-utils';
import { editNodeContent } from '@/lib/stream_tree';
import { getLinearMessages, type TreeHistory } from '@/lib/tree_history';
import type { Interjection } from '@/lib/types';
import { InterjectionMarker } from '../InterjectionMarker';
import { ThinkingFold } from '../ThinkingFold';

const said = (id: string, status: Interjection['status'], step: number | null): Interjection =>
  ({ id, text: `${id} 的字`, urgent: false, status, step, created_at: 1 });

describe('沒送達的插話', () => {
  // 給過模型、那一輪重試全部失敗而退回的，還帶著當時的步數
  const items = [said('late', 'undelivered', 1), said('heard', 'delivered', 2), said('taken', 'retracted', null)];

  it('排在送達的後面、寫明沒來得及送達；收回的不列', () => {
    render(<InterjectionMarker interjections={items} />);
    expect(screen.getAllByRole('listitem').map(row => row.textContent)).toEqual([
      '你的補充在第 2 步送達heard 的字', '這句沒來得及送達late 的字',
    ]);
  });

  it('不送給模型', () => {
    expect(withInterjectionNotes('回答', items)).toBe('〔本回合中使用者補充（第 2 步）：heard 的字〕\n\n回答');
  });
});

describe('改過的回覆', () => {
  it('預設收著，點開看得到原本寫的', () => {
    const { container } = render(<ThinkingFold thinking="原本寫的" title="這則改過，點開看原本寫的" />);
    expect(container.querySelector('.lucide-history')).toBeInTheDocument(); // 不畫成思考
    expect(screen.queryByText('原本寫的')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '這則改過，點開看原本寫的' }));
    expect(screen.getByText('原本寫的')).toBeInTheDocument();
  });

  it('送給模型的歷史、匯出給別的軟體的檔都只有現在的字', () => {
    const tree: TreeHistory = { currentId: 'a1', messages: {
      u1: { id: 'u1', parentId: null, childrenIds: ['a1'], role: 'user', content: '問' },
      a1: { id: 'a1', parentId: 'u1', childrenIds: [], role: 'assistant', content: '原本寫的' },
    } };
    const edited = editNodeContent(tree, 'a1', '改過的');
    expect(edited.messages.a1.replacedContent).toBe('原本寫的');
    expect(buildApiHistory(getLinearMessages(edited), 'u1', '問', { toolRecords: true }))
      .toEqual([{ role: 'user', content: '問' }, { role: 'assistant', content: '改過的' }]);
    const exported = JSON.stringify(formatToOpenWebUI({ id: 's', title: 't', updatedAt: 1, messages: edited }, 'm'));
    expect(exported).toContain('改過的');
    expect(exported).not.toContain('原本寫的');
  });
});
