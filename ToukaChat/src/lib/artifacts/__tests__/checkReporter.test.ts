/**
 * ADR-0339：預覽框裡的回報程式。抽出 script 內文，用假的 window／document 跑一次，看它記了什麼、
 * 什麼時候送；也確認兩種預覽文件都把它放在成品程式之前。父層不執行這段（ADR-0114 不變式 1），
 * 這裡只在測試裡跑固定字串。
 */
import { describe, it, expect, vi } from 'vitest';
import { buildCheckReporter, buildReactSrcDoc, buildWebSrcDoc } from '../sandbox';
import { CHECK_CHANNEL, MAX_FRAME_PROBLEMS, readFrameMessage, REPORT_DELAY_MS } from '../renderCheck';

type Listener = (event: Record<string, unknown>) => void;

function runReporter(nonce = 'nonce-1') {
  const html = buildCheckReporter(nonce);
  const body = html.replace(/^<script>/, '').replace(/<\/script>$/, '');
  const windowListeners: Record<string, Listener[]> = {};
  const documentListeners: Record<string, Listener[]> = {};
  const parent = { postMessage: vi.fn() };
  let later: (() => void) | undefined;
  const win = {
    parent,
    addEventListener: (type: string, fn: Listener) => { (windowListeners[type] ??= []).push(fn); },
  };
  const doc = {
    addEventListener: (type: string, fn: Listener) => { (documentListeners[type] ??= []).push(fn); },
  };
  const fakeTimeout = (fn: () => void, ms: number) => { expect(ms).toBe(REPORT_DELAY_MS); later = fn; };
  new Function('window', 'document', 'setTimeout', body)(win, doc, fakeTimeout);
  const fire = (type: string, event: Record<string, unknown> = {}) =>
    (windowListeners[type] ?? []).forEach((fn) => fn(event));
  const fireDoc = (type: string, event: Record<string, unknown>) =>
    (documentListeners[type] ?? []).forEach((fn) => fn(event));
  const finish = () => {
    fire('load');
    later?.();
    return parent.postMessage.mock.calls.at(-1)?.[0] as Record<string, unknown>;
  };
  return { parent, fire, fireDoc, finish };
}

describe('回報程式', () => {
  it('一開始就送「我在」，帶頻道、nonce 和這次執行的 run', () => {
    const { parent } = runReporter('abc');
    expect(parent.postMessage).toHaveBeenCalledTimes(1);
    const [hello, target] = parent.postMessage.mock.calls[0];
    expect(target).toBe('*');
    expect(hello).toMatchObject({ type: 'hello', channel: CHECK_CHANNEL, nonce: 'abc' });
    expect(typeof hello.run).toBe('string');
  });

  it('run 長度固定，不管瀏覽器把亂數轉成多長的字串，父層都收', () => {
    const random = vi.spyOn(Math, 'random').mockReturnValue(1e-300); // 轉成 36 進位有幾百字
    try {
      const { parent } = runReporter('abc');
      expect(readFrameMessage(parent.postMessage.mock.calls[0][0], 'abc')).not.toBeNull();
    } finally {
      random.mockRestore();
    }
  });

  it('load 之後等一下才回報，同一次執行的 run 相同；沒有問題就是空清單', () => {
    const { parent, finish } = runReporter();
    const report = finish();
    expect(report).toMatchObject({ type: 'report', problems: [] });
    expect(report.run).toBe(parent.postMessage.mock.calls[0][0].run);
  });

  it('記沒接住的錯誤、Promise 拒絕、React 錯誤顯示器；同一則只記一次', () => {
    const { fire, finish } = runReporter();
    fire('error', { message: 'ReferenceError: x is not defined' });
    fire('error', { message: 'ReferenceError: x is not defined' });
    fire('unhandledrejection', { reason: { message: 'boom' } });
    fire('touka-artifact-problem', { detail: '不支援匯入：recharts' });
    expect(finish().problems).toEqual([
      'ReferenceError: x is not defined',
      'Unhandled promise rejection: boom',
      '不支援匯入：recharts',
    ]);
  });

  it('被離線規則擋下的資源只記主機名稱；拿不到網址也照記', () => {
    const { fireDoc, finish } = runReporter();
    fireDoc('securitypolicyviolation', { blockedURI: 'https://cdn.example.com/lib.js?token=secret', effectiveDirective: 'script-src-elem' });
    fireDoc('securitypolicyviolation', { blockedURI: 'inline', effectiveDirective: 'img-src' });
    const problems = finish().problems as string[];
    expect(problems[0]).toBe('Blocked by the offline preview policy (script-src-elem): cdn.example.com');
    expect(problems[0]).not.toContain('secret');
    expect(problems[1]).toBe('Blocked by the offline preview policy (img-src)');
  });

  it('先設上限再送', () => {
    const { fire, finish } = runReporter();
    for (let i = 0; i < MAX_FRAME_PROBLEMS + 5; i += 1) fire('error', { message: `e${i}` });
    expect(finish().problems).toHaveLength(MAX_FRAME_PROBLEMS);
  });

  it('兩種預覽文件都把回報程式放在成品程式之前（CSP 之後）', () => {
    const web = buildWebSrcDoc('<p>USER</p>', 'fit', 'n-web');
    expect(web.indexOf('"n-web"')).toBeGreaterThan(web.indexOf('Content-Security-Policy'));
    expect(web.indexOf('"n-web"')).toBeLessThan(web.indexOf('<p>USER</p>'));
    const react = buildReactSrcDoc({
      runtime: '/*RT*/', code: '/*USER*/', scaleMode: 'fit', nonce: 'n-react',
      messages: { noComponent: 'a', noImportPrefix: 'b', runtimeUnavailable: 'c' },
    });
    expect(react.indexOf('"n-react"')).toBeLessThan(react.indexOf('/*RT*/'));
    expect(react.indexOf('"n-react"')).toBeLessThan(react.indexOf('/*USER*/'));
    // React 的錯誤顯示器也交給回報程式
    expect(react).toMatch(/__artifactError=function\(m\)\{window\.dispatchEvent\(new CustomEvent\("touka-artifact-problem"/);
  });
});
