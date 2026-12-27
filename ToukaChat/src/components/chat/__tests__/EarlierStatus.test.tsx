/** 往上拿較早的訊息拿得怎樣（ADR-0302 修訂）：讀屏的一句、拿不到時可以再試。 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import i18n from '@/lib/i18n';
import { EarlierStatus } from '../EarlierStatus';

describe('EarlierStatus', () => {
  afterEach(() => i18n.changeLanguage('zh-TW'));

  it('還沒拿過就不出聲，但位置先在：之後換成的字讀屏才唸得到', () => {
    const { rerender } = render(<EarlierStatus loaded={0} failed={false} onRetry={vi.fn()} />);
    const said = screen.getByRole('status');
    expect(said).toBeEmptyDOMElement();
    rerender(<EarlierStatus loaded={30} failed={false} onRetry={vi.fn()} />);
    expect(screen.getByRole('status')).toBe(said);
    expect(said).toHaveTextContent('已經往上載入 30 則較早的訊息');
    expect(said).toHaveClass('sr-only');
    expect(screen.queryByRole('button')).toBeNull();
  });

  it.each([1, 30])('英文不分單複數（%i 則）', async (loaded) => {
    await i18n.changeLanguage('en');
    render(<EarlierStatus loaded={loaded} failed={false} onRetry={vi.fn()} />);
    expect(screen.getByRole('status')).toHaveTextContent(`Earlier messages loaded above: ${loaded}`);
  });

  it('拿不到：說出來，按了就再試；之前拿到幾則先不說', () => {
    const onRetry = vi.fn();
    render(<EarlierStatus loaded={30} failed onRetry={onRetry} />);
    expect(screen.getByRole('status')).toHaveTextContent(/^較早的訊息沒有拿到。$/);
    const retry = screen.getByRole('button', { name: '較早的訊息沒有拿到。 再試一次' });
    expect(retry.parentElement).toHaveClass('absolute', 'bottom-2'); // 放上緣會蓋住正在看的那則的開頭
    fireEvent.click(retry);
    expect(onRetry).toHaveBeenCalledTimes(1);
  });
});
