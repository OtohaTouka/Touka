/**
 * 清單裡每一則的外框（ADR-0302 修訂）：對話裡的照舊；往上滑才拿到的，另外標出細線、只有文字的交界、
 * 當時什麼都沒存下來的那則，而且裡面的標示不會讓讀屏把舊事當成剛發生。
 */
import { describe, expect, it } from 'vitest';
import { render, screen } from '@testing-library/react';
import type { PastMessage } from '@/lib/chat/earlierMessages';
import type { MessageNode } from '@/lib/tree_history';
import { MessageFrame } from '../MessageFrame';
import { useLiveRole } from '../PastMessageContext';

const TEXT_ONLY = '從這裡往上只留下文字，圖片和工具步驟當時沒有存';
const NOTHING_LEFT = '這則只有圖片、附件或工具步驟，當時沒有存下來';

const past = (whole: boolean, extra: Partial<MessageNode> = {}): PastMessage => ({
  node: { id: 'n1', role: 'user', content: 'text', parentId: null, childrenIds: [], ...extra }, whole,
});

/** 訊息裡會讓讀屏馬上唸出來的標示。 */
function Notices() {
  return <><p role={useLiveRole('alert')}>failed</p><p role={useLiveRole('status')}>stopped</p></>;
}

function draw(props: { past?: PastMessage; below?: PastMessage; isIDE?: boolean; compact?: boolean }) {
  const { container } = render(
    <MessageFrame isIDE={false} compact={false} divider={<hr data-testid="line" />} {...props}>
      <article>message</article><Notices />
    </MessageFrame>,
  );
  return container.firstElementChild as HTMLElement;
}

describe('對話裡的', () => {
  it.each([
    ['一般', {}, 'w-full min-w-0 overflow-hidden px-6 pb-8'],
    ['緊湊', { compact: true }, 'w-full min-w-0 overflow-hidden px-6 pb-4'],
    ['IDE', { isIDE: true }, 'w-full min-w-0 overflow-hidden px-3 pb-2'],
  ])('%s：外框和以前一樣，不多任何東西', (_name, props, className) => {
    const frame = draw(props);
    expect(frame.className).toBe(className);
    expect([...frame.children].map(child => child.tagName)).toEqual(['ARTICLE', 'P', 'P']);
    expect(screen.getByRole('alert')).toHaveTextContent('failed');
    expect(screen.getByRole('status')).toHaveTextContent('stopped');
  });
});

describe('往上滑才拿到的', () => {
  it('裡面的失敗與停下的標示照樣看得到，但不讓讀屏唸成剛發生的事', () => {
    draw({ past: past(true), below: past(true) });
    expect(screen.getByText('failed')).toBeInTheDocument();
    expect(screen.getByText('stopped')).toBeInTheDocument();
    expect(screen.queryByRole('alert')).toBeNull();
    expect(screen.queryByRole('status')).toBeNull();
  });

  it('只有最後一則（底下就是對話裡的）有細線', () => {
    draw({ past: past(true), below: past(true) });
    expect(screen.queryByTestId('line')).toBeNull();
  });

  it.each([
    ['一般', {}, ['bottom-0', 'h-8'], 'pb-8'],
    ['緊湊', { compact: true }, ['bottom-1', 'h-4'], 'pb-4'], // 往上一點，才不會黏住下一則
    ['IDE', { isIDE: true }, ['bottom-0', 'h-4'], 'pb-2'], // 留白只有一半，再往上會壓到上一則的按鈕
  ])('%s：細線浮在原有的留白裡，這一列的高度不變', (_name, props, place, room) => {
    const frame = draw({ past: past(true), ...props });
    const holder = screen.getByTestId('line').parentElement!;
    expect(holder).toHaveClass('absolute', ...place);
    expect(frame).toHaveClass('relative', room);
    expect([...frame.children].filter(child => !child.classList.contains('absolute')).map(child => child.tagName))
      .toEqual(['ARTICLE', 'P', 'P']);
  });
});

describe('以前只存文字的', () => {
  it.each([
    ['底下是整則都在的', past(true), true],
    ['底下就是對話裡的', undefined, true],
    ['底下也只有文字', past(false), false],
  ])('%s：交界%#', (_name, below, says) => {
    draw({ past: past(false), below });
    expect(screen.queryAllByText(TEXT_ONLY)).toHaveLength(says ? 1 : 0);
  });

  it('整則都在的不說', () => {
    draw({ past: past(true), below: past(false) });
    expect(screen.queryByText(TEXT_ONLY)).toBeNull();
  });

  it.each([['沒有字', ''], ['只有空白', ' \n ']])('%s、別的也沒存下來：說一句，不畫空泡泡', (_name, content) => {
    draw({ past: past(false, { content }), below: past(false) });
    expect(screen.getByText(NOTHING_LEFT)).toHaveClass('text-right');
    expect(screen.queryByRole('article')).toBeNull();
  });

  it('AI 的那則靠左', () => {
    draw({ past: past(false, { role: 'assistant', content: '' }), below: past(false) });
    expect(screen.getByText(NOTHING_LEFT)).not.toHaveClass('text-right');
  });

  // 以前換家存的沒有記號，但圖片、步驟、思考都在：有什麼就畫什麼
  it.each([
    ['有字', { content: 'hi' }],
    ['有附件', { content: '', attachment: { type: 'image', url: 'data:,', name: 'a.png' } }],
    ['有步驟', { content: '', steps: [{ id: 's', tool: 'read', args: {}, status: 'success' }] }],
    ['有思考', { content: '', thinking: 'hm' }],
  ] as [string, Partial<MessageNode>][])('%s就照樣畫', (_name, extra) => {
    draw({ past: past(false, extra), below: past(false) });
    expect(screen.getByRole('article')).toBeInTheDocument();
    expect(screen.queryByText(NOTHING_LEFT)).toBeNull();
  });

  it.each([['整則都在、本來就沒有字', true], ['對話裡的', false]])('%s：照樣畫', (_name, whole) => {
    draw(whole ? { past: past(true, { content: '' }), below: past(true) } : {});
    expect(screen.getByRole('article')).toBeInTheDocument();
    expect(screen.queryByText(NOTHING_LEFT)).toBeNull();
  });

  it('空的步驟清單等於沒有步驟', () => {
    draw({ past: past(false, { content: '', steps: [] }), below: past(false) });
    expect(screen.getByText(NOTHING_LEFT)).toBeInTheDocument();
  });

  it('剛好是最後一則、又什麼都沒留下：說明、交界、細線都在', () => {
    draw({ past: past(false, { content: '' }) });
    expect(screen.getByText(NOTHING_LEFT)).toBeInTheDocument();
    expect(screen.getByText(TEXT_ONLY)).toBeInTheDocument();
    expect(screen.getByTestId('line')).toBeInTheDocument();
  });
});
