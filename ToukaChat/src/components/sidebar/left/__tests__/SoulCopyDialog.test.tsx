/**
 * 刪除對話的視窗：兩個寫明結果的按鈕，預設焦點在取消；不能說滿的地方照伺服器回的情形加上。
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { SoulCopyRequest } from '@/hooks/useSessionActions';
import i18n from '@/lib/i18n';
import type { SoulCopyView } from '@/lib/types';
import { SoulCopyDialog } from '../SoulCopyDialog';

const onAnswer = vi.fn();
const onCancel = vi.fn();
const returnFocus = vi.fn();
const request = (view: Partial<SoulCopyView> = {}, state?: SoulCopyRequest['state']): SoulCopyRequest => ({
  id: 'a', title: '去年的 <旅行>', state,
  view: { kind: 'home', messages: 0, may_delete: true, merged: false, others_wrote: false, import_file: false, ...view },
});
const show = (view?: Partial<SoulCopyView>, state?: SoulCopyRequest['state']) =>
  render(<SoulCopyDialog request={request(view, state)} onAnswer={onAnswer} onCancel={onCancel} returnFocus={returnFocus} />);
const buttons = () => screen.getAllByRole('button').map(button => button.textContent);
const says = (text: string) => expect(screen.getByRole('dialog')).toHaveTextContent(text);
const silent = (text: string) => expect(screen.getByRole('dialog')).not.toHaveTextContent(text);

describe('SoulCopyDialog', () => {
  beforeEach(() => vi.clearAllMocks());
  afterEach(async () => { await i18n.changeLanguage('zh-TW'); });

  it('以前的家：說清楚只刪一邊它還記得、之後沒有地方單獨刪、哪些還在', () => {
    show();
    expect(screen.getByRole('dialog', { name: '刪除「去年的 <旅行>」？' })).toBeInTheDocument();
    says('對話會從你的清單拿掉，救不回來。');
    says('這段以前是家，靈魂另外留了整段原文，還有一份每次說話都會帶著的摘要。只刪你這邊的，它還是記得；裡面有照片的話，它就看不到了。');
    says('這次沒一起刪，之後就沒有地方可以單獨刪這一段了。');
    says('靈魂那份也刪之後，它查以前的對話就找不到這段。它自己記下的事、在別段對話裡引用過的、你傳過的檔案、以前的備份還在。');
    expect(buttons()).toEqual(['只刪我這邊的', '連靈魂那份也刪', '取消']);
    for (const only of ['和別段的摘要寫在一起', '別人說的話', '匯入的檔案', '主人', '查不出', '則以前搬進']) silent(only);
  });

  it('切分過的：說大約搬走幾則', () => {
    show({ kind: 'split', messages: 128 });
    says('較早的約 128 則以前搬進了靈魂的舊對話庫。只刪你這邊的，它想查還是查得到；裡面有照片的話，它就看不到了。');
    silent('以前是家');
  });

  it('英文也有，一則時不說 messages', async () => {
    await i18n.changeLanguage('en');
    const { unmount } = show({ kind: 'split', messages: 128, merged: true, others_wrote: true, import_file: true });
    says('About 128 earlier messages were moved to the soul\'s old conversations. If you delete only yours, it can still look them up, but it can no longer see any photos in them.');
    says('If you don\'t delete its copy now, there is no way to delete just this one later.');
    says('After that, the soul won\'t find this when it looks up old conversations.');
    expect(buttons()).toEqual(['Delete only mine', 'Delete the soul\'s copy too', 'Cancel']);
    unmount();
    show({ kind: 'split', messages: 1 });
    says('About 1 earlier message was moved to the soul\'s old conversations. If you delete only yours, it can still look it up, but it can no longer see a photo in it.');
    expect(screen.getByRole('dialog').textContent).not.toMatch(/soul_copy|\{\{/);
  });

  it('有那種情形才加的三句', () => {
    show({ merged: true, others_wrote: true, import_file: true });
    says('已經和別段的摘要寫在一起，那裡可能還剩一點。');
    says('裡面也有別人說的話');
    says('當初匯入的檔案還在，靈魂讀得到；要拿掉得自己刪那個檔。');
  });

  it.each([
    [{ kind: 'home' as const }, '靈魂那裡另外有一份，會留著：對話和靈魂都是你的才能一起刪。如果這是別人的對話，刪掉之後他那邊也會不見，他也沒有地方再刪靈魂那份了。', '只刪對話'],
    [{ kind: 'split' as const }, '對話和靈魂都是你的才能一起刪。', '只刪對話'],
    [{ kind: 'unknown' as const }, '現在查不出靈魂那裡有沒有另外留一份。想連它那份一起刪，請晚一點再來。', '只刪我這邊的'],
  ])('不能一起刪時不給那個按鈕，也不說會一起刪（%j）', (view, why, only) => {
    show({ ...view, may_delete: false, merged: true, others_wrote: true, import_file: true });
    says(why);
    says('對話會從你的清單拿掉，救不回來。');
    expect(buttons()).toEqual([only, '取消']);
    for (const wrong of ['之後就沒有地方', '也刪之後', '別人說的話', '匯入的檔案', '摘要寫在一起']) silent(wrong);
  });

  it('對話已經在別處刪掉了：說靈魂那份還在，這裡只能從清單拿掉', () => {
    show({ kind: 'left_behind', may_delete: false });
    says('這段對話已經在別處刪掉了。靈魂那裡還有一份，現在沒有地方可以單獨刪。');
    expect(buttons()).toEqual(['從清單拿掉', '取消']);
    for (const wrong of ['救不回來', '別人的對話', '查不出']) silent(wrong);
  });

  it('預設焦點在取消；按哪個就回哪個', async () => {
    show();
    await waitFor(() => expect(screen.getByRole('button', { name: '取消' })).toHaveFocus());
    fireEvent.click(screen.getByRole('button', { name: '只刪我這邊的' }));
    fireEvent.click(screen.getByRole('button', { name: '連靈魂那份也刪' }));
    expect(onAnswer.mock.calls).toEqual([[false], [true]]);
    expect(onCancel).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: '取消' }));
    expect(onCancel).toHaveBeenCalledTimes(1);
  });

  it('Esc 等於取消，焦點還給側欄', async () => {
    const { rerender } = show();
    fireEvent.keyDown(screen.getByRole('dialog'), { key: 'Escape' });
    expect(onCancel).toHaveBeenCalledTimes(1);
    expect(onAnswer).not.toHaveBeenCalled();
    rerender(<SoulCopyDialog request={null} onAnswer={onAnswer} onCancel={onCancel} returnFocus={returnFocus} />);
    await waitFor(() => expect(returnFocus).toHaveBeenCalled());
  });

  it('點外面等於取消', async () => {
    show();
    await waitFor(() => expect(screen.getByRole('button', { name: '取消' })).toHaveFocus());
    fireEvent.pointerDown(document.body, { button: 0 });
    fireEvent.click(document.body);
    await waitFor(() => expect(onCancel).toHaveBeenCalledTimes(1));
    expect(onAnswer).not.toHaveBeenCalled();
  });

  it('刪的時候說正在刪，三個按鈕都標成不能按', () => {
    const { unmount } = show();
    for (const button of screen.getAllByRole('button')) expect(button).toHaveAttribute('aria-disabled', 'false');
    unmount();
    show({}, 'busy');
    says('正在刪…');
    for (const button of screen.getAllByRole('button')) expect(button).toHaveAttribute('aria-disabled', 'true');
  });

  it.each([
    ['failed' as const, '沒刪成，對話還在，請再按一次。'],
    ['half' as const, '沒刪完，對話還在；靈魂那份可能已經少了一部分。請再按一次「連靈魂那份也刪」。'],
    ['changed' as const, '對話剛有新內容，請再按一次。'],
  ])('沒刪成說對話還在（%s）', (state, text) => {
    show({}, state);
    expect(screen.getByRole('alert')).toHaveTextContent(text);
  });
});
