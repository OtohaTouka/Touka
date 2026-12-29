/** ADR-0386：送給模型的歷史，無痕由這裡組、會存檔的由後端 utils/web_history.py 組；同一份案例檔，一字不差。 */
import { describe, expect, it } from 'vitest';
import golden from './webHistory.golden.json';
import { buildApiHistory } from '../buildApiMessage';

type Linear = Parameters<typeof buildApiHistory<string>>[0];

describe('webHistory golden file (shared with the backend)', () => {
  it.each(golden.cases.map(c => [c.name, c] as const))('%s', (_name, c) => {
    const path = JSON.parse(JSON.stringify(c.path)) as Linear;
    const out = buildApiHistory(path, path[path.length - 1].id, c.said, { toolRecords: !c.group });
    expect(out).toEqual(c.path.map((node, i) => ({ role: node.role, content: c.expected[i] })));
  });
});
