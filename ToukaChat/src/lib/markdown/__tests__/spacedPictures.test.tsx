/**
 * 檔名有空白、沒有用 <> 包住的圖片（ADR-0386）：Markdown 不當成圖片，這裡補回來。只在有專案的對話補；
 * 有協定的、程式碼裡的、刻意跳脫的不碰；補出來的照樣要經過「是不是專案裡的路徑」。
 */
import { describe, expect, it, vi } from 'vitest';
import { render } from '@testing-library/react';
import { SafeMarkdown } from '@/components/markdown/SafeMarkdown';
import { ProjectPictures } from '@/lib/projectPictures';
import { spacedPictures } from '../spacedPictures';

vi.mock('@/lib/connections', () => ({ getActiveProxyUrl: () => 'http://localhost:8000' }));
vi.mock('@/hooks/useSignedPicture', () => ({
  useSignedPicture: (path: string) => ({ picture: { url: `data:,${path}`, checked: 0 }, retry: vi.fn(), loaded: vi.fn(), broken: vi.fn() }),
}));

const project = { projectId: 'p1', onComputer: false, openPicture: vi.fn() };
function show(text: string, inProject = true) {
  const { container } = render(
    <ProjectPictures.Provider value={inProject ? project : null}><SafeMarkdown>{text}</SafeMarkdown></ProjectPictures.Provider>,
  );
  const pictures = [...container.querySelectorAll('img')].map((img) =>
    [img.alt, new URLSearchParams((img.getAttribute('src') ?? '').split('?')[1]).get('path')]);
  return { pictures, text: container.textContent };
}

describe('spacedPictures', () => {
  it.each([
    ['![第三輪](renders/第 3 輪.png)', [['第三輪', 'renders/第 3 輪.png']]],
    ['前 ![a](x y.png) 中 ![b](shot (1).JPG) 後', [['a', 'x y.png'], ['b', 'shot (1).JPG']]],
    ['- **看** ![](a b c.svg)', [['a b c.svg', 'a b c.svg']]],
    ['![a](100% ok.png)', [['a', '100% ok.png']]],
    ['![a](<x y.png>) ![b](x%20y.png)', [['a', 'x y.png'], ['b', 'x y.png']]], // 本來就對的寫法不變
    ['![a](foo bar) ![b](c d.png)', [['b', 'c d.png']]],
  ])('%s', (text, pictures) => {
    expect(show(text).pictures).toEqual(pictures);
  });

  it('前後的字都還在', () => {
    expect(show('前 ![a](x y.png) 後').text).toBe('前  後');
  });

  it.each([
    '![x](https://evil.example/a b.png)', '![x](data:image/svg+xml, x.svg)', '`![x](a b.png)`', '```\n![x](a b.png)\n```',
    '\\![x](a.png)', '![x](a b.txt)', '![x](a b.png', '![x](a b.png "標題")',
  ])('%s 不補', (text) => {
    expect(show(text).pictures).toEqual([]);
  });

  it.each(['![x](https://evil.example/a b.png)', '![x](data:image/svg+xml, x.svg)'])('有協定的字照原樣：%s', (text) => {
    expect(show(text).text).toBe(text);
  });

  it('補出來的路徑跑出專案，照樣擋', () => {
    const { pictures, text } = show('![x](../a b.png)');
    expect(pictures).toEqual([]);
    expect(text).toContain('路徑不在這個專案裡');
  });

  it('一長串沒寫完的開頭不會愈找愈慢', () => {
    const text = { type: 'text', value: '![a'.repeat(60_000) };
    const started = performance.now();
    spacedPictures()({ type: 'root', children: [text] });
    expect(performance.now() - started).toBeLessThan(1_000);
  });

  it('沒有專案的對話不補', () => {
    expect(show('![x](a b.png)', false)).toEqual({ pictures: [], text: '![x](a b.png)' });
  });
});
