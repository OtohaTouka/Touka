"use client";

import { useState } from 'react';
import type { TFunction } from 'i18next';
import { useTranslation } from 'react-i18next';
import { ChevronDown, ChevronRight, Settings2 } from 'lucide-react';
import type { TurnNotice } from '@/lib/chat/turnNotices';
import { formatToTaipeiTime } from '@/lib/time_utils';
import { showWords } from '@/lib/visible_text';

const VERSION = 1; // 句子表的版本
const MOST = 5; // 一則最多列幾項
const OFTEN = 9_999; // 改過幾次、還有幾項最多寫到這麼多
const LAST_MS = 253_402_271_999_000; // 台北 9999 年最後一天
const NAMES = /^[^\n]{1,40}(\n[^\n]{1,40}){0,4}$/u; // 一到五個名稱，用換行分開
// 種類、值與來源和後端 ToukaProxy/src/models/environment.py 一樣（測試讀那個檔比對）；以前的值另外可以是 none
const VALUES: ReadonlyMap<unknown, RegExp> = new Map([
  ['network', /^(off|on)$/],
  ['folder', /^(none|read|write|run)$/],
  ['folder_usable', /^(no|yes)$/],
  ['given', /^(none|yes)$/],
  ['shared', /^yes$/],
  ['lease', /^(none|on|paused)$/],
  ['helper', /^(off|on)$/],
  ['helper_version', /^[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}$/],
  ['pairing', /^(none|on)$/],
]);
const SOURCES: readonly unknown[] = ['user', 'touka', 'helper', 'auto', 'soul', 'unknown'];

const whole = (value: unknown, least: number, most: number): value is number =>
  Number.isInteger(value) && (value as number) >= least && (value as number) <= most;

/** 第 n 項；有一格不對就整項不要。 */
function readChange(params: Record<string, unknown>, n: number) {
  const [kind, before, value, by, at, after, names, others, times, first] =
    ['kind', 'before', 'value', 'by', 'at', 'after', 'names', 'more_names', 'times', 'first'].map(key => params[`${key}_${n}`]);
  const fits = (one: unknown): one is string => typeof one === 'string' && VALUES.get(kind)?.test(one) === true;
  if (typeof kind !== 'string' || !fits(value) || !(before === 'none' || fits(before))) return null;
  if (typeof by !== 'string' || !SOURCES.includes(by) || !whole(at, 1, LAST_MS)) return null;
  if (after !== undefined && !whole(after, 0, LAST_MS)) return null;
  if (names !== undefined && !(typeof names === 'string' && NAMES.test(names))) return null;
  if (others !== undefined && !whole(others, 1, 999)) return null;
  const often = whole(times, 2, OFTEN) && whole(first, 1, at) ? { times, first } : null;
  if (!often && (times !== undefined || first !== undefined || before === value)) return null;
  return { kind, before, value, by, at, after, names: names?.split('\n') ?? [], others: others ?? 0, often };
}

type Change = NonNullable<ReturnType<typeof readChange>>;

/** 存檔裡的參數再驗一次：讀得懂的那幾項，和沒有列出來的還有幾項；一項都讀不懂是 `null`。 */
export function readEnvironmentNotice(notice?: TurnNotice): { changes: Change[]; more: number } | null {
  const params: Record<string, unknown> = notice?.params ?? {};
  if (params.v !== VERSION || !whole(params.count, 1, MOST)) return null;
  const changes = Array.from({ length: params.count }, (_, index) => readChange(params, index + 1)).filter(one => one !== null);
  return changes.length > 0 ? { changes, more: whole(params.more, 1, OFTEN) ? params.more : 0 } : null;
}

const clock = (at: number) =>
  formatToTaipeiTime(at, { year: 'numeric', month: 'numeric', day: 'numeric', hour: 'numeric', minute: 'numeric' });
// 名稱最後才放進這個位置（私用字元，`showWords` 之後的名稱裡不會有）：名稱裡的 `{{by}}` 不能被當成要填的格子
const NAMES_HERE = '\ue000';

/** 一項寫成一行：什麼時候、改成什麼、誰改的；改過好幾次的再寫從什麼時候起改了幾次。 */
function sentence({ kind, before, value, by, at, after, names, others, often }: Change, t: TFunction): string {
  const say = (key: string, params: Record<string, string | number> = {}) => t(`chat.turn_notice.environment.${key}`, params);
  let when = clock(at);
  if (after !== undefined && after >= at) when = say('at_or_before', { at: when }); // 不知道隔了多久
  else if (after !== undefined && clock(after) !== when) when = say('between', { from: clock(after), to: when });

  let folders = others > 0 ? say('names_more', { names: NAMES_HERE, n: others }) : NAMES_HERE;
  if (names.length === 0) folders = others > 1 ? say('some_folders', { n: others }) : say('one_folder');

  let phrase = `${kind}_${value}`;
  if (kind === 'helper_version') phrase = kind;
  else if (kind === 'folder' && before === 'none' && value !== 'none') phrase = 'folder_opened';
  else if (kind === 'lease' && before === 'paused' && value === 'on') phrase = 'lease_resumed';

  const parts = { at: when, what: say(phrase, { name: folders, value }), by: say(`by_${by}`) };
  const line = often ? say('line_often', { ...parts, often: say('often', { times: often.times, first: clock(often.first) }) }) : say('line', parts);
  return line.replace(NAMES_HERE, () => names.map(name => say('name', { name: showWords(name) })).join(say('join')));
}

/** 這一輪告訴了靈魂哪些設定改過（ADR-0397）：收合一行灰字，點開看每一項。 */
export function EnvironmentNotice({ changes, more }: { changes: Change[]; more: number }) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const Arrow = open ? ChevronDown : ChevronRight;
  return (
    <div data-testid="environment-notice" className="text-muted-foreground">
      <button
        type="button"
        onClick={() => setOpen(!open)}
        aria-expanded={open}
        className="flex min-h-6 items-center gap-1 text-left hover:text-foreground transition-colors"
      >
        <Settings2 className="w-3.5 h-3.5 shrink-0" />
        <span className="min-w-0 break-words">{t('chat.turn_notice.environment_changed', { count: changes.length + more })}</span>
        <Arrow className="w-3.5 h-3.5 shrink-0" />
      </button>
      {open && (
        <ul className="mt-1 flex flex-col gap-1.5 border-l-2 border-border/50 pl-3">
          {changes.map((change, index) => <li key={index} className="min-h-6 break-words">{sentence(change, t)}</li>)}
          {more > 0 && <li className="min-h-6 break-words">{t('chat.turn_notice.environment.more', { n: more })}</li>}
        </ul>
      )}
    </div>
  );
}
