import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { WeekdayPicker } from '../WeekdayPicker';

const NAMES = ['週一', '週二', '週三', '週四', '週五', '週六', '週日'];

describe('WeekdayPicker', () => {
    it('七顆按鈕，0 是週一；說得出是台北時間、沒選就是每天', () => {
        render(<WeekdayPicker value={[0, 6]} onChange={vi.fn()} />);
        expect(screen.getAllByRole('button').map(button => button.textContent)).toEqual(NAMES);
        expect(screen.getAllByRole('button', { pressed: true }).map(button => button.textContent)).toEqual(['週一', '週日']);
        expect(screen.getByRole('group')).toHaveAccessibleName(/台北時間.*沒選就是每天/);
    });

    it.each(NAMES.map((name, day) => [name, day] as const))('按「%s」選到 %i，不動別天，照順序回報', (name, day) => {
        const onChange = vi.fn();
        const others = [2, 3].filter(d => d !== day);
        render(<WeekdayPicker value={others} onChange={onChange} />);
        fireEvent.click(screen.getByRole('button', { name }));
        expect(onChange).toHaveBeenCalledWith([...others, day].sort());
    });

    it('再按一次就取消那一天', () => {
        const onChange = vi.fn();
        render(<WeekdayPicker value={[0, 2, 4]} onChange={onChange} />);
        fireEvent.click(screen.getByRole('button', { name: '週三' }));
        expect(onChange).toHaveBeenCalledWith([0, 4]);
    });
});
