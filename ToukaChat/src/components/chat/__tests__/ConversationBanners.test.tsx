/** 對話最上面的橫幅：連著哪個專案、模型離線。一般對話放在清單裡，家對話放在清單上方（ADR-0302 修訂）。 */
import { describe, expect, it } from 'vitest';
import { render, screen } from '@testing-library/react';
import { ConversationBanners } from '../ConversationBanners';

const PROJECT = '目前對話已關聯專案';

describe('ConversationBanners', () => {
  it('兩樣都沒有就什麼都不畫', () => {
    const { container } = render(<ConversationBanners />);
    expect(container).toBeEmptyDOMElement();
  });

  it('連著專案：寫出專案的名字', () => {
    render(<ConversationBanners project={{ name: '我的專案' }} />);
    expect(screen.getByText('我的專案').parentElement).toHaveTextContent(PROJECT);
  });

  it('模型離線：寫出模型的名字；連著專案時兩條都在，專案在上面', () => {
    const { container } = render(<ConversationBanners project={{ name: 'P' }} offlineModel="Model X" />);
    expect(container.children).toHaveLength(2);
    expect(container.children[0]).toHaveTextContent(PROJECT);
    expect(container.children[1]).toHaveTextContent('Model X');
    expect(container.children[1]).not.toHaveTextContent(PROJECT);
  });
});
