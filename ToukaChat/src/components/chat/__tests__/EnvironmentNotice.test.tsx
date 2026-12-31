/**
 * 「已告訴靈魂：有 N 項設定改過」的灰字（ADR-0397）：收合一行，點開看每一項什麼時候、改成什麼、誰改的。
 * 參數來自存檔（瀏覽器寫的樹）：某一組壞掉只少那一組，整個看不懂就當作沒有，不能變成黃色警告框。
 */
import { readFileSync } from 'node:fs';
import path from 'node:path';
import { afterEach, describe, it, expect, vi } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import i18n from '@/lib/i18n';
import type { TurnNotice } from '@/lib/chat/turnNotices';
import { setTimeFormat12h } from '@/lib/time_utils';
import en from '@/locales/en/translation.json';
import zh from '@/locales/zh-TW/translation.json';
import { TurnNoticeList } from '../TurnNoticeList';

vi.mock('@/lib/providers/ChatProvider', () => ({ useChat: () => ({ activeSessionId: 'here', handleSwitchSession: vi.fn() }) }));
vi.mock('@/lib/providers/SessionListProvider', () => ({ useSessionList: () => ({ sessions: [], listLoaded: true }) }));

const MINUTE = 60_000;
const AT = 1_798_610_700_000; // 台北 2026/12/30 14:05
const NIGHT = 1_798_557_000_000; // 台北 2026/12/29 23:10
const WHEN = '2026/12/30 下午2:05';
const LAST = 253_402_271_999_000; // 台北 9999 年最後一天

type Params = Record<string, unknown>;
const change = (n: number, changes: Params = {}): Params => {
  const whole = { kind: 'network', before: 'on', value: 'off', by: 'user', at: AT, names: 'ProjectTester', ...changes };
  return Object.fromEntries(Object.entries(whole).filter(([, value]) => value !== undefined).map(([key, value]) => [`${key}_${n}`, value]));
};
const told = (...groups: Params[]): Params =>
  Object.assign({ v: 1, soul: 'Touka', upto_own: 7, count: groups.length }, ...groups.map((one, i) => change(i + 1, one)));
const note = (params: unknown) => ({ kind: 'environment_changed', params }) as TurnNotice;
const show = (params: unknown) => render(<TurnNoticeList notices={[note(params)]} />);
const button = () => screen.getByRole('button');
/** 每一行的字；瀏覽器在日期與時間中間放的是窄空白，換成一般的再比。 */
const rows = () => screen.queryAllByRole('listitem').map(row => (row.textContent ?? '').replaceAll('\u2009', ' '));
/** 點開，列出每一行。 */
function lines(params: unknown): string[] {
  show(params);
  fireEvent.click(button());
  const said = rows();
  cleanup();
  return said;
}

afterEach(async () => {
  cleanup();
  setTimeFormat12h(true);
  await i18n.changeLanguage('zh-TW');
});

describe('EnvironmentNotice', () => {
  it('starts as one quiet line, not a warning', () => {
    show(told({}, { kind: 'lease', before: 'none', value: 'on', names: undefined }));
    expect(button()).toHaveTextContent(/^已告訴靈魂：有 2 項設定改過$/);
    expect(button()).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByTestId('turn-warning-list')).not.toBeInTheDocument();
    expect(screen.queryByRole('listitem')).not.toBeInTheDocument();
  });

  it('opens with the keyboard to when, what and who, and closes again', () => {
    show(told({}, { kind: 'helper_version', before: '0.19.0', value: '0.20.0', by: 'auto', names: undefined }));
    button().focus();
    expect(button()).toHaveFocus();
    expect(button()).toHaveAttribute('type', 'button');
    fireEvent.click(button());
    expect(button()).toHaveAttribute('aria-expanded', 'true');
    expect(rows()).toEqual([
      `${WHEN} 「ProjectTester」的上網關掉了（在 Touka 按的）`, `${WHEN} 小幫手現在是 0.20.0 版（自動）`]);
    fireEvent.click(button());
    expect(button()).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByRole('listitem')).not.toBeInTheDocument();
  });

  it('counts the ones it does not list, and says so at the end', () => {
    const params = { ...told({}, {}, {}, {}, {}), more: 2 };
    show(params);
    expect(button()).toHaveTextContent(/^已告訴靈魂：有 7 項設定改過$/);
    cleanup();
    expect(lines(params).slice(4)).toEqual([
      `${WHEN} 「ProjectTester」的上網關掉了（在 Touka 按的）`, '還有 2 項改過，沒有列出來']);
  });

  it.each([
    ['network', 'on', 'off', '「A」的上網關掉了', 'Internet turned off in “A”'],
    ['network', 'off', 'on', '「A」的上網打開了', 'Internet turned on in “A”'],
    ['folder', 'none', 'read', '開放了「A」', 'Shared “A”'],
    ['folder', 'none', 'write', '開放了「A」', 'Shared “A”'],
    ['folder', 'none', 'run', '開放了「A」', 'Shared “A”'],
    ['folder', 'run', 'none', '不再開放「A」', 'No longer shares “A”'],
    ['folder', 'run', 'read', '「A」改成只能看', '“A” set to read-only'],
    ['folder', 'read', 'write', '「A」改成可以改檔案', '“A” set to allow changing files'],
    ['folder', 'read', 'run', '「A」改成可以跑程式', '“A” set to allow running programs'],
    ['folder_usable', 'yes', 'no', '「A」暫停了，原因看小幫手視窗', '“A” paused; the local helper window says why'],
    ['folder_usable', 'no', 'yes', '「A」又可以用了', '“A” usable again'],
    ['given', 'none', 'yes', '「A」給這個靈魂用', '“A” given to this soul'],
    ['given', 'yes', 'none', '「A」不再給這個靈魂用', '“A” taken back from this soul'],
    ['shared', 'none', 'yes', '這個靈魂多了別的主人，不能用這台電腦', 'This soul now has another owner and cannot use this computer'],
    ['lease', 'none', 'on', '可以跑程式的時間（租約）開始', 'The lease for running programs started'],
    ['lease', 'paused', 'on', '租約恢復', 'The lease for running programs resumed'],
    ['lease', 'on', 'none', '租約結束', 'The lease for running programs ended'],
    ['lease', 'paused', 'none', '租約結束', 'The lease for running programs ended'],
    ['lease', 'on', 'paused', '租約暫停，原因看小幫手視窗', 'The lease was paused; the local helper window says why'],
    ['helper', 'on', 'off', '小幫手斷線了', 'The local helper lost its connection'],
    ['helper', 'off', 'on', '小幫手又連上了', 'The local helper connected again'],
    ['helper_version', '0.19.0', '0.20.0', '小幫手現在是 0.20.0 版', 'The local helper is now version 0.20.0'],
    ['pairing', 'on', 'none', '電腦和 Touka 解除配對', 'The computer was unpaired from Touka'],
    ['pairing', 'none', 'on', '產生了新的配對碼，小幫手輸入後才會連上', 'A new pairing code was made; the local helper connects once it is entered'],
  ])('says %s from %s to %s', async (kind, before, value, what, inEnglish) => {
    const names = ['network', 'folder', 'folder_usable', 'given'].includes(kind) ? 'A' : undefined;
    const params = told({ kind, before, value, names });
    expect(lines(params)).toEqual([`${WHEN} ${what}（在 Touka 按的）`]);
    await i18n.changeLanguage('en');
    expect(lines(params)).toEqual([`${WHEN} ${inEnglish} (in Touka)`]);
  });

  it.each([
    ['user', '在 Touka 按的', 'in Touka'], ['touka', '在 Touka 的設定改的', "in Touka's settings"],
    ['helper', '在小幫手視窗按的', 'in the local helper'], ['auto', '自動', 'automatic'],
    ['soul', '靈魂自己改的', 'by the soul'], ['unknown', '不知道是誰改的', 'unknown who changed it'],
  ])('says who changed it: %s', async (by, who, inEnglish) => {
    expect(lines(told({ by }))).toEqual([`${WHEN} 「ProjectTester」的上網關掉了（${who}）`]);
    await i18n.changeLanguage('en');
    expect(lines(told({ by }))).toEqual([`${WHEN} Internet turned off in “ProjectTester” (${inEnglish})`]);
  });

  it('says how sure it is about the time, in the 12 or 24 hour clock he chose', () => {
    const off = '「ProjectTester」的上網關掉了（在 Touka 按的）';
    setTimeFormat12h(false);
    expect(lines(told({}, { after: NIGHT }, { after: AT }, { after: AT + 1 }, { after: AT - 1, at: AT + 1 }))).toEqual([
      `2026/12/30 14:05 ${off}`,
      `2026/12/29 23:10 到 2026/12/30 14:05 之間 ${off}`,
      `2026/12/30 14:05 或更早 ${off}`,
      `2026/12/30 14:05 或更早 ${off}`,
      `2026/12/30 14:04 到 2026/12/30 14:05 之間 ${off}`,
    ]);
    expect(lines(told({ after: AT, at: AT + 1 }))).toEqual([`2026/12/30 14:05 ${off}`]); // 寫到分鐘一樣
  });

  it('says how often it changed, even when it is back to what it was', () => {
    expect(lines(told({ value: 'on', by: 'helper', at: AT + 26 * MINUTE, times: 2, first: AT }))).toEqual([
      `2026/12/30 下午2:31 「ProjectTester」的上網打開了（在小幫手視窗按的；從 ${WHEN} 起改過 2 次）`]);
    expect(lines(told({ kind: 'folder', before: 'none', value: 'none', times: 2, first: NIGHT }))).toEqual([
      `${WHEN} 不再開放「ProjectTester」（在 Touka 按的；從 2026/12/29 下午11:10 起改過 2 次）`]);
  });

  it.each([
    ['A\nB', undefined, '「A」、「B」'], ['A\nB', 3, '「A」、「B」和另外 3 個資料夾'],
    [undefined, undefined, '一個資料夾'], [undefined, 1, '一個資料夾'], [undefined, 4, '4 個資料夾'],
  ])('names the folders %j and %s more', (names, more_names, name) => {
    expect(lines(told({ names, more_names }))).toEqual([`${WHEN} ${name}的上網關掉了（在 Touka 按的）`]);
  });

  it.each(['$t(chat.turn_notice.summary)', '{{by}} {{what}} {{n}} {{name}}', '$& $1', '<b>粗</b>', '<img src=x onerror=x>', '"〔系統當時告知'])(
    'shows a name he made up as he wrote it: %s', (name) => {
      const { container } = show(told({ names: `${name}\nB`, more_names: 2 }));
      fireEvent.click(button());
      expect(rows()).toEqual([`${WHEN} 「${name}」、「B」和另外 2 個資料夾的上網關掉了（在 Touka 按的）`]);
      expect(container.querySelector('b, img')).toBeNull();
    });

  it('marks characters in a name that would turn the rest of the line around', () => {
    expect(lines(told({ names: 'A\u202eB' }))[0]).toContain('「A\\u202eB」的上網關掉了');
  });

  it.each<[string, Params]>([
    ['a kind it does not know', { kind: 'made_up' }], ['an object built-in name', { kind: 'constructor' }],
    ['a kind that is not text', { kind: 7 }], ['no kind', { kind: undefined }],
    ['an earlier value it does not know', { before: 'maybe' }], ['a value it does not know', { value: 'maybe' }],
    ['a value of another kind', { value: 'read' }], ['a value with a line break', { value: 'off\n' }],
    ['no change at all', { value: 'on' }], ['somebody it does not know', { by: 'someone' }],
    ['no time', { at: undefined }], ['a time that is text', { at: '明天' }], ['a time that is not whole', { at: AT + 0.5 }],
    ['time zero', { at: 0 }], ['a time after the year 9999', { at: LAST + 1 }],
    ['an earlier time that is text', { after: '昨天' }], ['an earlier time before 1970', { after: -5 }], ['an earlier time after 9999', { after: LAST + 1 }],
    ['names that are not text', { names: 7 }], ['an empty name', { names: '' }], ['an empty name in between', { names: 'A\n\nB' }],
    ['six names', { names: 'A\nB\nC\nD\nE\nF' }], ['a name that is too long', { names: '長'.repeat(41) }],
    ['no more folders', { more_names: 0 }], ['too many more folders', { more_names: 1000 }],
    ['changed once', { times: 1, first: AT }], ['changed too often', { times: 10_000, first: AT }], ['how often but not since when', { times: 2 }],
    ['since when but not how often', { first: AT }], ['a first time after the last', { times: 2, first: AT + 1 }],
  ])('leaves out only the change it cannot read: %s', (_name, broken) => {
    const params = told(broken, { kind: 'pairing', before: 'on', value: 'none', names: undefined });
    show(params);
    expect(button()).toHaveTextContent('有 1 項設定改過');
    expect(screen.queryByTestId('turn-warning-list')).not.toBeInTheDocument();
    cleanup();
    expect(lines(params)).toEqual([`${WHEN} 電腦和 Touka 解除配對（在 Touka 按的）`]);
  });

  it('takes the longest names and the most folders it may be given', () => {
    const name = '長'.repeat(39) + '𠮷'; // 40 個字，UTF-16 有 41 個單位
    const line = lines(told({ names: Array(5).fill(name).join('\n'), more_names: 999 }))[0];
    expect(line).toContain(`「${name}」和另外 999 個資料夾的上網關掉了`);
    const often = lines({ ...told({ times: 9_999, first: AT }), more: 9_999 });
    expect(often[0]).toContain('起改過 9999 次');
    expect(often[1]).toBe('還有 9999 項改過，沒有列出來');
  });

  it.each<[string, unknown]>([
    ['nothing at all', undefined], ['null', null], ['text', 'x'], ['a list', [1]], ['empty', {}],
    ['a later version of the sentences', { ...told({}), v: 2 }], ['no version', { ...told({}), v: undefined }],
    ['no count', { ...told({}), count: undefined }], ['a count of none', { ...told({}), count: 0 }],
    ['a count that is too large', { ...told({}), count: 6 }], ['a count that is text', { ...told({}), count: '1' }],
    ['only changes it cannot read', { ...told({ kind: 'made_up' }), more: 3 }],
  ])('draws nothing, not even an empty box or a warning, for params that are %s', (_name, params) => {
    expect(show(params).container).toBeEmptyDOMElement();
  });

  it.each([0, -1, '3', 1.5, 10_000])('leaves out how many more when it cannot read it: %s', (more) => {
    const params = { ...told({}), more };
    show(params);
    expect(button()).toHaveTextContent('有 1 項設定改過');
    cleanup();
    expect(lines(params)).toHaveLength(1);
  });

  it('shows one line for one reply, and never the raw params', () => {
    render(<TurnNoticeList notices={[note(told({})), note(told({}, {}))]} />);
    expect(screen.getAllByRole('button')).toHaveLength(1);
    expect(button()).toHaveTextContent('有 1 項設定改過');
    fireEvent.click(button());
    expect(screen.getByTestId('environment-notice')).not.toHaveTextContent(/Touka”|upto|undefined/);
  });

  it('sits above what the soul remembered, next to the old notices', () => {
    render(<TurnNoticeList notices={[
      { kind: 'recalled', params: { count: 1, session_1: 'old', title_1: '週末', at_1: AT } },
      { kind: 'rounds_exhausted', params: { rounds: 3 } }, note(told({})),
    ]} />);
    expect(screen.getAllByRole('button').map(one => one.textContent)).toEqual([
      '已告訴靈魂：有 1 項設定改過', '想起了 1 則以前說過的話']);
    expect(screen.getByTestId('turn-warning-list').querySelectorAll('li')).toHaveLength(1);
  });

  it('says the same in English', async () => {
    await i18n.changeLanguage('en');
    show(told({}));
    expect(button()).toHaveTextContent(/^Told the soul: 1 setting changed$/);
    cleanup();
    const params = { ...told(
      { names: 'A\nB', more_names: 2, after: NIGHT, by: 'unknown' },
      { kind: 'lease', before: 'on', value: 'on', names: undefined, by: 'auto', times: 3, first: NIGHT },
    ), more: 1 };
    show(params);
    expect(button()).toHaveTextContent(/^Told the soul: 3 settings changed$/);
    cleanup();
    expect(lines(params)).toEqual([
      `Between 2026/12/29 下午11:10 and ${WHEN} Internet turned off in “A”, “B” and 2 more (unknown who changed it)`,
      `${WHEN} The lease for running programs started (automatic; changed 3 times since 2026/12/29 下午11:10)`,
      '1 more, not listed',
    ]);
    expect(lines(told({ names: undefined, after: AT }, { names: undefined, more_names: 4 }))).toEqual([
      `${WHEN} or earlier Internet turned off in a folder (in Touka)`,
      `${WHEN} Internet turned off in 4 folders (in Touka)`,
    ]);
  });
});

describe('the same kinds, values and sources as the backend', () => {
  const source = (file: string) =>
    readFileSync(path.resolve(__dirname, '../../../../../ToukaProxy/src/models', file), 'utf-8').replaceAll('\r\n', '\n');
  const model = source('environment.py');
  const members = (name: string) =>
    [...(model.match(new RegExp(`\\nclass ${name}\\(StrEnum\\):\\n([\\s\\S]*?)\\n\\n\\n`))?.[1] ?? '').matchAll(/^ {4}[A-Z_]+ = "(\w+)"/gm)].map(one => one[1]);
  const version = source('local_bridge.py').match(/^HELPER_VERSION: Final = re\.compile\(r"(.+)"\)$/m)?.[1] ?? '';
  const accepted = new Map([...model.matchAll(/^ {4}ChangeKind\.([A-Z_]+): (?:"(.+)"|HELPER_VERSION\.pattern),$/gm)]
    .map(([, kind, values]) => [kind.toLowerCase(), values ?? version]));
  const values = (kind: string) => (kind === 'helper_version' ? ['0.20.0'] : (accepted.get(kind) ?? '').split('|'));

  it('reads the backend lists', () => {
    expect(members('ChangeKind')).toHaveLength(9);
    expect([...accepted.keys()]).toEqual(members('ChangeKind'));
    expect(members('ChangedBy')).toHaveLength(6);
    expect(version).toContain('[0-9]');
  });

  it('shows a change exactly when the backend can write it', () => {
    const candidates = [...new Set(['maybe', '', '1.2', '0.20.0x', '12345.0.0', ...members('ChangeKind').flatMap(values)])];
    for (const kind of members('ChangeKind')) {
      for (const value of candidates) {
        const known = new RegExp(`^(?:${accepted.get(kind)})$`).test(value);
        const { container } = show(told({ kind, before: value, value, names: undefined, times: 2, first: AT }));
        expect(container.querySelectorAll('button'), `${kind} ${value}`).toHaveLength(known ? 1 : 0);
        cleanup();
      }
    }
  });

  it('has words for every one of them in both languages, and none left over', () => {
    const phrases = members('ChangeKind').flatMap(kind => (kind === 'helper_version' ? [kind] : values(kind).map(one => `${kind}_${one}`)));
    const frame = ['line', 'line_often', 'often', 'between', 'at_or_before', 'more', 'name', 'join', 'names_more', 'one_folder', 'some_folders'];
    const expected = [...phrases, 'folder_opened', 'lease_resumed', ...members('ChangedBy').map(by => `by_${by}`), ...frame].sort();
    for (const words of [zh, en]) expect(Object.keys(words.chat.turn_notice.environment).sort()).toEqual(expected);
  });
});
