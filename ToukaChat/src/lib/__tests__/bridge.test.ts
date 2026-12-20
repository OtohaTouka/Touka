// 「套用到專案」：只有 VS Code 收得到；瀏覽器裡沒有對象，不假裝成功，也不打後端沒有的端點。
import { afterEach, expect, it, vi } from 'vitest';
import { bridgeApplyArtifact } from '../bridge';

const apply = { content: 'let a = 1;', title: 'a.js', type: 'code' };
const host = window as unknown as { vscode?: { postMessage: (message: unknown) => void } };

afterEach(() => { delete host.vscode; vi.unstubAllGlobals(); });

it('VS Code 裡：交給擴充功能', () => {
  const postMessage = vi.fn();
  host.vscode = { postMessage };
  expect(bridgeApplyArtifact(apply)).toBe(true);
  expect(postMessage).toHaveBeenCalledWith({ command: 'touka.applyArtifact', ...apply });
});

it('瀏覽器裡：不算成功，也不送請求', () => {
  const fetch = vi.fn();
  vi.stubGlobal('fetch', fetch);
  expect(bridgeApplyArtifact(apply)).toBe(false);
  expect(fetch).not.toHaveBeenCalled();
});
