/**
 * 網頁和後端都在本機、只是一邊寫 localhost、一邊寫 127.0.0.1 時，網頁換成後端的名字（login-refresh PR 1）。
 * 兩個名字在瀏覽器是不同網站，後端給的續期 cookie（SameSite=Lax）存不下，重新整理就登出。
 */
import { describe, expect, it, vi } from 'vitest';
import {
  LOOPBACK_REDIRECT_MARKER,
  browserNavigation,
  loopbackRedirectTarget,
  settleLoopbackHost,
  type PageNavigation,
} from '../canonical_host';

const DEFAULT = 'http://localhost:8000';
const MARK = `${LOOPBACK_REDIRECT_MARKER}=1`;

describe('loopbackRedirectTarget', () => {
  it('網頁是 127.0.0.1、後端是 localhost：換成 localhost，埠、路徑、查詢、# 都不變', () => {
    expect(loopbackRedirectTarget('http://127.0.0.1:3001/?view=chat&session=X#m1', DEFAULT, DEFAULT))
      .toBe(`http://localhost:3001/?view=chat&session=X&${MARK}#m1`);
  });

  it('反過來也換：網頁是 localhost、後端是 127.0.0.1', () => {
    const backend = 'http://127.0.0.1:4902';
    expect(loopbackRedirectTarget('http://localhost:4903/login', backend, backend))
      .toBe(`http://127.0.0.1:4903/login?${MARK}`);
  });

  it('查詢字串原樣保留，不重新編碼', () => {
    expect(loopbackRedirectTarget('http://127.0.0.1:3001/?q=a%20b&x=%E4%B8%AD', DEFAULT, DEFAULT))
      .toBe(`http://localhost:3001/?q=a%20b&x=%E4%B8%AD&${MARK}`);
  });

  it('後端網址帶 /v1 或結尾斜線，和預設比對前先正規化', () => {
    expect(loopbackRedirectTarget('http://127.0.0.1:3001/', 'http://localhost:8000/v1', 'http://localhost:8000/'))
      .toBe(`http://localhost:3001/?${MARK}`);
  });

  it('兩邊名字一樣：不換', () => {
    expect(loopbackRedirectTarget('http://localhost:3001/', DEFAULT, DEFAULT)).toBeNull();
  });

  it('後端網址是空的（和網頁同一個來源）：不換', () => {
    expect(loopbackRedirectTarget('http://127.0.0.1:3001/', '', '')).toBeNull();
  });

  it('生效的後端網址和建置預設不同（使用者在設定頁改過）：不換', () => {
    expect(loopbackRedirectTarget('http://127.0.0.1:3001/', 'http://localhost:9000', DEFAULT)).toBeNull();
  });

  it.each([
    ['網頁是 [::1]', 'http://[::1]:3001/', DEFAULT],
    ['後端是 [::1]', 'http://127.0.0.1:3001/', 'http://[::1]:8000'],
    ['網頁是區網 IP', 'http://192.168.1.5:3001/', DEFAULT],
    ['後端是公開網域', 'http://127.0.0.1:3001/', 'https://touka.example.com'],
    ['VS Code 擴充的網頁', 'vscode-webview://abc/index.html', DEFAULT],
  ])('%s：不換', (_label, page, backend) => {
    expect(loopbackRedirectTarget(page, backend, backend)).toBeNull();
  });

  it('http 和 https 不同：不換', () => {
    expect(loopbackRedirectTarget('https://127.0.0.1:3001/', DEFAULT, DEFAULT)).toBeNull();
  });

  it('網址帶著剛換過的記號：不再換（兩邊設定互相指向對方時不會來回跳）', () => {
    expect(loopbackRedirectTarget(`http://127.0.0.1:3001/?${MARK}`, DEFAULT, DEFAULT)).toBeNull();
  });

  it('網址解析失敗：不換', () => {
    expect(loopbackRedirectTarget('not a url', DEFAULT, DEFAULT)).toBeNull();
    expect(loopbackRedirectTarget('http://127.0.0.1:3001/', 'not a url', 'not a url')).toBeNull();
  });
});

function fakeNav(href: string) {
  const nav = { href, replace: vi.fn<(url: string) => void>(), replaceUrl: vi.fn<(url: string) => void>() };
  return nav satisfies PageNavigation;
}

describe('settleLoopbackHost', () => {
  it('名字不一致：換頁並回 true（呼叫端不再續期）', () => {
    const nav = fakeNav('http://127.0.0.1:3001/?view=chat');
    expect(settleLoopbackHost(DEFAULT, DEFAULT, nav)).toBe(true);
    expect(nav.replace).toHaveBeenCalledWith(`http://localhost:3001/?view=chat&${MARK}`);
    expect(nav.replaceUrl).not.toHaveBeenCalled();
  });

  it('帶著記號：只拿掉記號、不換頁，其他查詢與 # 原樣', () => {
    const nav = fakeNav(`http://localhost:3001/?view=chat&${MARK}#m1`);
    expect(settleLoopbackHost(DEFAULT, DEFAULT, nav)).toBe(false);
    expect(nav.replaceUrl).toHaveBeenCalledWith('http://localhost:3001/?view=chat#m1');
    expect(nav.replace).not.toHaveBeenCalled();
  });

  it('只有記號一個查詢：拿掉後沒有問號', () => {
    const nav = fakeNav(`http://localhost:3001/login?${MARK}`);
    expect(settleLoopbackHost(DEFAULT, DEFAULT, nav)).toBe(false);
    expect(nav.replaceUrl).toHaveBeenCalledWith('http://localhost:3001/login');
  });

  it('帶著記號、而且名字仍不一致（兩邊設定互相指向）：拿掉記號、不再換', () => {
    const nav = fakeNav(`http://127.0.0.1:3001/?${MARK}`);
    expect(settleLoopbackHost(DEFAULT, DEFAULT, nav)).toBe(false);
    expect(nav.replace).not.toHaveBeenCalled();
    expect(nav.replaceUrl).toHaveBeenCalledWith('http://127.0.0.1:3001/');
  });

  it('名字一致：什麼都不做', () => {
    const nav = fakeNav('http://localhost:3001/');
    expect(settleLoopbackHost(DEFAULT, DEFAULT, nav)).toBe(false);
    expect(nav.replace).not.toHaveBeenCalled();
    expect(nav.replaceUrl).not.toHaveBeenCalled();
  });
});

describe('browserNavigation', () => {
  it('拿掉記號只改網址、保留 history 原本的狀態（Next.js 寫進去的），不重新載入', () => {
    const state = { __NA: true, tree: 'kept' };
    window.history.replaceState(state, '', `/?view=chat&${MARK}`);
    const spy = vi.spyOn(window.history, 'replaceState');
    try {
      browserNavigation().replaceUrl('http://localhost:3000/?view=chat');
      expect(spy).toHaveBeenCalledWith(state, '', 'http://localhost:3000/?view=chat');
      expect(window.location.search).toBe('?view=chat');
    } finally {
      spy.mockRestore();
      window.history.replaceState(null, '', '/');
    }
  });
});
