/** 對話整理過的位置留的細線（ADR-0302 修訂）：只給名字與提示就能用，不綁家對話。 */
import { afterEach, describe, expect, it } from 'vitest';
import { render, screen } from '@testing-library/react';
import i18n from '@/lib/i18n';
import { HistoryDivider } from '../HistoryDivider';

const line = () => screen.getByRole('separator');

describe('HistoryDivider', () => {
  afterEach(() => i18n.changeLanguage('zh-TW'));

  it.each([
    ['有靈魂、有提示', { name: 'Alice', hint: '線以上只能看' }, '這條線以上整理過了，Alice要細節會自己翻 · 線以上只能看'],
    ['有靈魂', { name: 'Alice' }, '這條線以上整理過了，Alice要細節會自己翻'],
    ['沒有靈魂', {}, '這條線以上整理過了'],
    ['沒有靈魂、有提示', { hint: '線以上只能看' }, '這條線以上整理過了 · 線以上只能看'],
  ])('%s', (_name, props, said) => {
    render(<HistoryDivider {...props} />);
    expect(line()).toHaveTextContent(said, { normalizeWhitespace: true });
    expect(line()).toHaveAccessibleName(said); // 畫面上太長會截短，讀屏與滑鼠提示拿得到整句
    expect(line()).toHaveAttribute('title', said);
  });

  it('英文也說清楚是線的上面', async () => {
    await i18n.changeLanguage('en');
    render(<HistoryDivider name="Alice" hint={i18n.t('chat.earlier.read_only')} />);
    expect(line()).toHaveAccessibleName('Tidied up above this line; Alice looks up details when needed · View-only above this line');
  });

  it('名字照原樣寫出來，不當成標記', () => {
    render(<HistoryDivider name={'<b>A</b> & {{x}}'} />);
    expect(line()).toHaveTextContent('這條線以上整理過了，<b>A</b> & {{x}}要細節會自己翻');
    expect(line().querySelector('b')).toBeNull();
  });

  it('外面可以加自己的間距', () => {
    render(<HistoryDivider className="my-4" />);
    expect(line()).toHaveClass('my-4', 'w-full');
  });
});
