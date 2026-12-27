/**
 * 沒走完的也留下：沒送達的插話（只給畫面看，不送給模型）。
 */
import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { withInterjectionNotes } from '@/lib/chat/interjections';
import type { Interjection } from '@/lib/types';
import { InterjectionMarker } from '../InterjectionMarker';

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
