/**
 * ADR-0339：上一則回覆的成品預覽結果只送給 Touka 後端（兩種協定都帶），直連其他廠商時不帶。
 */
import { describe, it, expect } from 'vitest';
import { fetchChatStream, type ChatOptions } from '@/lib/connections';
import type { ArtifactRenderReports } from '@/lib/artifacts/renderCheck';

const noop = () => {};
const CHECKS: ArtifactRenderReports = {
  items: [{ kind: 'web', title: 'Page', status: 'error', problems: ['boom'] }],
  more: 0,
};

async function captureBody(extra: Partial<ChatOptions>): Promise<Record<string, unknown>> {
  let body: Record<string, unknown> = {};
  const opts: ChatOptions = { provider: 'proxy', baseUrl: 'http://localhost:8000', model: 'm', ...extra };
  await fetchChatStream([{ role: 'user', content: 'hi' }], opts, noop, noop, noop, noop, undefined, async (b) => {
    body = b as Record<string, unknown>;
    return false;
  });
  return body;
}

describe('fetchChatStream — artifact_checks', () => {
  it.each(['openai', 'anthropic'] as const)('%s 協定送給 Touka 後端時帶', async (protocol) => {
    expect((await captureBody({ protocol, artifactChecks: CHECKS })).artifact_checks).toEqual(CHECKS);
  });

  it('沒有結果就不帶', async () => {
    expect('artifact_checks' in (await captureBody({}))).toBe(false);
  });

  it.each(['openai', 'ollama', 'openrouter'] as const)('直連 %s 時不帶', async (provider) => {
    expect('artifact_checks' in (await captureBody({ provider, artifactChecks: CHECKS }))).toBe(false);
  });
});
