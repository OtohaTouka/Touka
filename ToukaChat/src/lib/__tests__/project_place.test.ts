/**
 * 專案表單的「資料夾在哪裡」（ADR-0378）：誰看得到哪些選項、送出什麼、什麼時候要先提醒，逐列釘住。
 */
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';
import type { Project, ProjectPlaceView } from '../types';
import {
  MAX_PROJECT_FOLDERS, placeDraft, placeMissing, placeNotices, placeToSend, withFolder,
  type PlaceDraft, type PlaceEdit, type PlaceRead,
} from '../project_place';

const A = { key: 'a'.repeat(64), name: 'ComfyUI' };
const B = { key: 'b'.repeat(64), name: 'models' };
const PROJECT: Project = { id: 'p', name: 'Games', root_path: '/ws/games', description: '', updatedAt: 0 };
const ELSEWHERE: Project = { ...PROJECT, root_path: '', on_computer: true };
const place = (more: Partial<ProjectPlaceView> = {}): ProjectPlaceView =>
  ({ where: 'touka', chosen: false, folders: [], main: null, touka_root: '/ws/games', seen: 's', ...more });
const mine = (more?: Partial<ProjectPlaceView>): PlaceRead => ({ kind: 'mine', place: place(more) });
const CHOSEN = mine({ where: 'computer', chosen: true, folders: [A, B], main: A.key, touka_root: '/ws/before' });
const leaving = (more: Partial<NonNullable<ProjectPlaceView['leaving']>> = {}) =>
  mine({ leaving: { no_download: null, avatar_of: [], ...more } });
const TOUKA = { seen: 's', to: 'touka' as const };

interface Row {
  project?: Project;
  read: PlaceRead | null;
  isAdmin: boolean;
  shows: Partial<PlaceDraft>;
  sends: ReturnType<typeof placeToSend>;
}

const ROWS: Record<string, Row> = {
  '一般使用者，新專案': {
    read: null, isAdmin: false,
    shows: { ask: 'path', from: null, to: 'touka', root: '' }, sends: { root_path: '', place: { seen: null, to: 'touka' } },
  },
  '一般使用者，自己的': {
    project: PROJECT, read: mine(), isAdmin: false,
    shows: { ask: 'path', to: 'touka', root: '/ws/games' }, sends: { root_path: '/ws/games', place: TOUKA },
  },
  '一般使用者，沒有主人的': {
    project: PROJECT, read: { kind: 'nobodys' }, isAdmin: false,
    shows: { ask: 'path', notMine: 'nobodys', lost: false }, sends: { root_path: '/ws/games' },
  },
  '管理員，新專案': {
    read: null, isAdmin: true,
    shows: { ask: 'both', from: null, to: 'touka', notMine: null }, sends: { root_path: '', place: { seen: null, to: 'touka' } },
  },
  '管理員，自己的，在 Touka 裡': {
    project: PROJECT, read: mine(), isAdmin: true,
    shows: { ask: 'both', from: 'touka', to: 'touka' }, sends: { root_path: '/ws/games', place: TOUKA },
  },
  '管理員，自己的，在電腦上': {
    project: ELSEWHERE, read: CHOSEN, isAdmin: true,
    shows: { ask: 'both', from: 'computer', to: 'computer', folders: [A, B], main: A.key, root: '/ws/before' },
    sends: { root_path: '', place: { seen: 's', to: 'computer', folders: [A.key, B.key], main: A.key } },
  },
  '被降級的主人，在電腦上': {
    project: ELSEWHERE, read: CHOSEN, isAdmin: false,
    shows: { ask: 'both', to: 'computer' },
    sends: { root_path: '', place: { seen: 's', to: 'computer', folders: [A.key, B.key], main: A.key } },
  },
  '清單是舊的：在別的分頁換了位置，用讀到的': {
    project: { ...PROJECT, root_path: '/ws/before' }, read: mine(), isAdmin: false,
    shows: { root: '/ws/games' }, sends: { root_path: '/ws/games', place: TOUKA },
  },
  '清單是舊的：在別的分頁改回 Touka 裡了': {
    project: ELSEWHERE, read: mine(), isAdmin: true,
    shows: { from: 'touka', to: 'touka', root: '/ws/games' }, sends: { root_path: '/ws/games', place: TOUKA },
  },
  '別的管理員，在 Touka 裡': {
    project: PROJECT, read: { kind: 'theirs' }, isAdmin: true,
    shows: { ask: 'both', notMine: 'theirs', to: 'touka' }, sends: { root_path: '/ws/games' },
  },
  '別的管理員，在電腦上': {
    project: ELSEWHERE, read: { kind: 'theirs' }, isAdmin: true,
    shows: { ask: 'nothing', notMine: 'theirs' }, sends: { root_path: '' },
  },
  '別的管理員，兩邊都有值的不把舊路徑送回去': {
    project: { ...ELSEWHERE, root_path: '/ws/old' }, read: { kind: 'theirs' }, isAdmin: true,
    shows: { ask: 'nothing' }, sends: { root_path: '' },
  },
  '管理員，沒有主人，在 Touka 裡': {
    project: PROJECT, read: { kind: 'nobodys' }, isAdmin: true,
    shows: { ask: 'both', notMine: 'nobodys', lost: false }, sends: { root_path: '/ws/games' },
  },
  '管理員，沒有主人，也沒有路徑': {
    project: ELSEWHERE, read: { kind: 'nobodys' }, isAdmin: true,
    shows: { ask: 'path', notMine: 'nobodys', lost: true }, sends: { root_path: '' },
  },
};

const draft = (project: Project | undefined, read: PlaceRead | null, edit: PlaceEdit = {}) => placeDraft(project, read, edit, true);

describe('專案的資料夾在哪裡（ADR-0378）', () => {
  it.each(Object.entries(ROWS))('%s', (_name, { project, read, isAdmin, shows, sends }) => {
    const shown = placeDraft(project, read, {}, isAdmin);
    expect(shown).toMatchObject(shows);
    expect(placeToSend(read, shown)).toEqual(sends);
    expect(placeNotices(project, read, shown)).toEqual([]);
  });

  it('改過的留著；沒碰過的，重讀之後跟著新的', () => {
    const later = mine({ where: 'computer', folders: [B], main: B.key, seen: 'new' });
    expect(draft(ELSEWHERE, later, { main: null })).toMatchObject({ folders: [B], main: null, to: 'computer' });
    expect(draft(PROJECT, mine(), { to: 'computer', root: '/x' })).toMatchObject({ to: 'computer', root: '/x', from: 'touka' });
  });

  it('建新資料夾時看的是資料夾名稱，不是路徑；改到電腦上就不看', () => {
    const fresh = draft(undefined, null);
    expect(placeMissing('n', fresh)).toBe('root');
    expect(placeMissing('n', fresh, ' ')).toBe('folder');
    expect(placeMissing('', fresh, 'a')).toBe('name');
    expect(placeMissing('n', fresh, 'a')).toBeNull();
    expect(placeMissing('n', draft(undefined, null, { to: 'computer' }), 'a')).toBe('folders');
  });

  it('從零個開始勾第一個時自動算主要的；拿掉主要的不自動換', () => {
    const step = (from: PlaceDraft, folder: typeof A, on: boolean) => ({ ...from, ...withFolder(from, folder, on) }) as PlaceDraft;
    const one = step(draft(undefined, null, { to: 'computer' }), A, true);
    expect(one).toMatchObject({ folders: [A], main: A.key });
    const two = step(one, B, true);
    expect(two).toMatchObject({ folders: [A, B], main: A.key });
    expect(step(two, B, false)).toMatchObject({ folders: [A], main: A.key });
    const without = step(two, A, false);
    expect(without).toMatchObject({ folders: [B], main: null });
    expect(step(without, A, true)).toMatchObject({ folders: [B, A], main: null });
    expect(step(step(without, B, false), A, true)).toMatchObject({ folders: [A], main: A.key });
  });

  it.each<[string, string, PlaceDraft, ReturnType<typeof placeMissing>]>([
    ['沒有名稱', ' ', draft(PROJECT, mine()), 'name'],
    ['沒有路徑', 'n', draft(undefined, null), 'root'],
    ['路徑只有空白', 'n', draft(PROJECT, mine(), { root: ' ' }), 'root'],
    ['新專案一個都沒勾', 'n', draft(undefined, null, { to: 'computer' }), 'folders'],
    ['Touka 改到電腦一個都沒勾', 'n', draft(PROJECT, mine(), { to: 'computer' }), 'folders'],
    ['原本就在電腦上，全部拿掉', 'n', draft(ELSEWHERE, CHOSEN, { folders: [] }), null],
    ['勾了一個', 'n', draft(undefined, null, { to: 'computer', folders: [A] }), null],
    ['找不到主人也沒有路徑的，可以留空', 'n', draft(ELSEWHERE, { kind: 'nobodys' }), null],
    ['別人電腦上的，只改名稱', 'n', draft(ELSEWHERE, { kind: 'theirs' }), null],
  ])('還缺什麼：%s', (_name, name, shown, missing) => {
    expect(placeMissing(name, shown)).toBe(missing);
  });

  it.each<[string, Project | undefined, PlaceRead | null, PlaceEdit, string[]]>([
    ['新專案', undefined, null, { root: '/x' }, []],
    ['Touka 裡換位置', PROJECT, mine(), { root: '/x' }, ['moved']],
    ['別人的，在 Touka 裡換位置', PROJECT, { kind: 'theirs' }, { root: '/x' }, ['moved']],
    ['改到電腦上', PROJECT, mine(), { to: 'computer' }, ['to_computer', 'download_first']],
    ['改到電腦上，能下載', PROJECT, leaving(), { to: 'computer' }, ['to_computer', 'download_first']],
    ['改到電腦上，不能下載，在 Docker 的專用空間裡', PROJECT, leaving({ no_download: { code: 'VALIDATION_ERROR', reason: 'no_git' } }), { to: 'computer' }, ['to_computer', 'cannot_download', 'copy_from_docker']],
    ['改到電腦上，別的專案也綁著', PROJECT, leaving({ no_download: { code: 'PROJECT_FOLDER_TAKEN' } }), { to: 'computer' }, ['to_computer', 'cannot_download', 'copy_from_docker']],
    ['改到電腦上，不在專用空間裡', PROJECT, leaving({ no_download: { code: 'VALIDATION_ERROR', reason: 'not_dedicated_space' } }), { to: 'computer' }, ['to_computer', 'cannot_download', 'copy_yourself']],
    ['改到電腦上，沒有專用空間', PROJECT, leaving({ no_download: { code: 'VALIDATION_ERROR', reason: 'project_space_unavailable' } }), { to: 'computer' }, ['to_computer', 'cannot_download', 'copy_yourself']],
    ['改到電腦上，資料夾不見了就不叫人去複製', PROJECT, leaving({ no_download: { code: 'PROJECT_FOLDER_MISSING' } }), { to: 'computer' }, ['to_computer', 'cannot_download']],
    ['改到電腦上，查不出來', PROJECT, leaving({ no_download: { code: 'SYSTEM_ERROR' } }), { to: 'computer' }, ['to_computer', 'leaving_unknown']],
    ['改到電腦上，有靈魂的形象', PROJECT, leaving({ avatar_of: ['Fay'] }), { to: 'computer' }, ['to_computer', 'download_first', 'avatar']],
    ['留在 Touka 裡就不提', PROJECT, leaving({ no_download: { code: 'SYSTEM_ERROR' }, avatar_of: ['Fay'] }), {}, []],
    ['改回 Touka 裡', ELSEWHERE, CHOSEN, { to: 'touka' }, ['to_touka', 'stops']],
    ['少一個', ELSEWHERE, CHOSEN, { folders: [A] }, ['stops']],
    ['換成另一個', ELSEWHERE, mine({ where: 'computer', folders: [A] }), { folders: [B] }, ['stops']],
    ['全部拿掉', ELSEWHERE, CHOSEN, { folders: [] }, ['none_left', 'stops']],
    ['只換主要的', ELSEWHERE, CHOSEN, { main: B.key }, []],
    ['本來就一個都沒有', ELSEWHERE, mine({ where: 'computer' }), {}, []],
    ['找不到主人的，填了路徑', ELSEWHERE, { kind: 'nobodys' }, { root: '/x' }, []],
  ])('先提醒：%s', (_name, project, read, edit, said) => {
    expect(placeNotices(project, read, draft(project, read, edit))).toEqual(said);
  });

  it('上限和後端收的一樣', () => {
    const openapi = JSON.parse(readFileSync(resolve(__dirname, '../../../../openapi.json'), 'utf-8'));
    expect(openapi.components.schemas.ProjectPlaceWish.properties.folders.maxItems).toBe(MAX_PROJECT_FOLDERS);
  });
});
