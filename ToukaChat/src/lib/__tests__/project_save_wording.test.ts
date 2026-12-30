/**
 * 專用空間的登記被拒絕時（ADR-0332），設定頁說得出原因：
 * 原因（detail.reason）優先，再來是專用空間的錯誤碼，其他一律是一般的「存不了」。
 * 清不掉 HOME 時，不會自己好的原因（掃描、執行器設定）說原因，其他說稍後再試。
 */
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, it, expect } from 'vitest';
import i18n from '@/lib/i18n';
import type { ErrorCode } from '@/lib/error_codes';
import { NEW_FOLDER_FAILED, projectSaveFailureText } from '../project_save_wording';

const t = i18n.t.bind(i18n);
const GENERIC = i18n.t('projects.projects_view.save_failed');
const NOT_CREATED: string[] = JSON.parse(readFileSync(resolve(__dirname, '../../../../openapi.json'), 'utf-8')).components.schemas.NotCreated.enum;
const REASONS = [
  'project_space_root',
  'project_not_top_level',
  'project_name_unsafe',
  'project_linked',
  'project_space_unavailable',
  'project_path_form',
];
const HOME_REASONS = [
  'protected_location',
  'scan_limit',
  'executor_no_project_root',
  'executor_project_root_mismatch',
];
const CODES: Array<[ErrorCode, string]> = [
  ['PROJECT_FOLDER_TAKEN', 'error.project.folder_taken'],
  ['PROJECT_FOLDER_MISSING', 'error.project.folder_missing'],
  ['PROJECT_HOME_NOT_CLEARED', 'error.project.home_not_cleared'],
  ['LOCAL_HELPER_NOT_PAIRED', 'error.local_helper.not_paired'],
  ['AUTH_ADMIN_REQUIRED', 'error.auth.admin_required'],
  ['PROJECT_FOLDER_EXISTS', 'error.project.folder_exists'],
  ['PROJECT_FOLDER_NOT_CREATED', 'error.project.folder_not_created'],
];
// 資料夾在哪裡（ADR-0378）：原因、錯誤碼 → 專案頁自己的說明
const PLACE_REASONS: Array<[ErrorCode, string]> = [
  ['VALIDATION_ERROR', 'folder_required'],
  ['VALIDATION_ERROR', 'outside_workspace'],
  ['AUTH_PERMISSION_DENIED', 'not_your_project'],
  ['AUTH_PERMISSION_DENIED', 'project_has_no_owner'],
  ['LOCAL_HELPER_FOLDER_NOT_LISTED', 'folders_unknown'],
  ['PROJECT_FOLDER_TAKEN', 'left_for_computer'],
  ['PROJECT_FOLDER_TAKEN', 'left_by_someone_else'],
  ['SYSTEM_ERROR', 'place_unknown'],
];
const PLACE_CODES: ErrorCode[] = [
  'LOCAL_HELPER_FOLDER_NOT_LISTED',
  'LOCAL_HELPER_NOT_PAIRED_HUMAN',
  'PROJECT_PLACE_CHANGED',
  'AUTH_STEP_UP_REQUIRED',
];

describe('projectSaveFailureText（專用空間的登記，ADR-0332）', () => {
  it.each(REASONS)('被拒原因 %s → 自己的說明（兩語都有）', (reason) => {
    const key = `projects.projects_view.space_reasons.${reason}`;
    expect(i18n.exists(key, { lng: 'zh-TW' })).toBe(true);
    expect(i18n.exists(key, { lng: 'en' })).toBe(true);
    const text = projectSaveFailureText(t, { code: 'VALIDATION_ERROR', reason });
    expect(text).toBe(i18n.t(key));
    expect(text).not.toBe(GENERIC);
  });

  it.each(CODES)('錯誤碼 %s → 錯誤碼自己的說明（兩語都有，原因不影響）', (code, key) => {
    expect(i18n.exists(key, { lng: 'zh-TW' })).toBe(true);
    expect(i18n.exists(key, { lng: 'en' })).toBe(true);
    expect(projectSaveFailureText(t, { code, reason: 'executor_unreachable' })).toBe(i18n.t(key));
  });

  it.each([
    ...PLACE_REASONS.map(([code, reason]) => [{ code, reason }, `projects.place.reasons.${reason}`] as const),
    ...PLACE_CODES.map((code) => [{ code }, `projects.place.codes.${code}`] as const),
  ])('資料夾在哪裡被拒：%o → 自己的說明（兩語都有）', (failure, key) => {
    expect(i18n.exists(key, { lng: 'zh-TW' })).toBe(true);
    expect(i18n.exists(key, { lng: 'en' })).toBe(true);
    expect(projectSaveFailureText(t, failure)).toBe(i18n.t(key));
  });

  it('刪除：同一套說明，沒有的說「刪除失敗」', () => {
    expect(projectSaveFailureText(t, {}, 'delete_failed')).toBe(i18n.t('projects.projects_view.delete_failed'));
    expect(projectSaveFailureText(t, { code: 'SYSTEM_ERROR', reason: 'place_unknown' }, 'delete_failed'))
      .toBe(i18n.t('projects.place.reasons.place_unknown'));
  });

  it.each(HOME_REASONS)('清不掉 HOME 的原因 %s → 自己的說明（兩語都有，不說稍後再試）', (reason) => {
    const key = `projects.projects_view.home_reasons.${reason}`;
    expect(i18n.exists(key, { lng: 'zh-TW' })).toBe(true);
    expect(i18n.exists(key, { lng: 'en' })).toBe(true);
    const text = projectSaveFailureText(t, { code: 'PROJECT_HOME_NOT_CLEARED', reason });
    expect(text).toBe(i18n.t(key));
    expect(text).not.toBe(i18n.t('error.project.home_not_cleared'));
  });

  it.each(NOT_CREATED)('不能建新資料夾的原因 %s → 自己的說明（兩語都有）', (reason) => {
    const key = `projects.new_folder.reasons.${reason}`;
    expect(i18n.exists(key, { lng: 'zh-TW' })).toBe(true);
    expect(i18n.exists(key, { lng: 'en' })).toBe(true);
    expect(projectSaveFailureText(t, { code: 'PROJECT_FOLDER_NOT_CREATED', reason }, NEW_FOLDER_FAILED)).toBe(i18n.t(key));
  });

  it.each([
    ['名稱不能用', { code: 'VALIDATION_ERROR' as ErrorCode, reason: 'new_folder_name' }, 'projects.new_folder.bad_name'],
    ['執行器沒好', { code: 'PROJECT_HOME_NOT_CLEARED' as ErrorCode, reason: 'executor_unreachable' }, 'projects.new_folder.executor'],
    ['清不掉、不會自己好的', { code: 'PROJECT_HOME_NOT_CLEARED' as ErrorCode, reason: 'scan_limit' }, 'projects.projects_view.home_reasons.scan_limit'],
    ['名稱還登記著、資料夾不見了', { code: 'PROJECT_FOLDER_TAKEN' as ErrorCode }, 'projects.new_folder.taken'],
    ['名稱還登記著、專案改到電腦上', { code: 'PROJECT_FOLDER_TAKEN' as ErrorCode, reason: 'left_for_computer' }, 'projects.new_folder.taken'],
    ['伺服器出錯', { code: 'SYSTEM_ERROR' as ErrorCode }, 'projects.projects_view.new_folder_failed'],
    ['斷線', {}, 'projects.projects_view.new_folder_failed'],
  ])('建新資料夾：%s → 自己的說明（兩語都有）', (_name, failure, key) => {
    expect(i18n.exists(key, { lng: 'zh-TW' })).toBe(true);
    expect(i18n.exists(key, { lng: 'en' })).toBe(true);
    expect(projectSaveFailureText(t, failure, NEW_FOLDER_FAILED)).toBe(i18n.t(key));
  });

  it.each([
    ['驗證錯誤但原因不認得', { code: 'VALIDATION_ERROR' as ErrorCode, reason: 'something_else' }],
    ['驗證錯誤沒有原因', { code: 'VALIDATION_ERROR' as ErrorCode }],
    ['專用空間的原因但不是驗證錯誤', { code: 'AUTH_PERMISSION_DENIED' as ErrorCode, reason: 'project_linked' }],
    ['專用空間的原因但沒有錯誤碼', { reason: 'project_linked' }],
    ['清不掉 HOME 的原因但是別的錯誤碼', { code: 'AUTH_PERMISSION_DENIED' as ErrorCode, reason: 'scan_limit' }],
    ['沒有權限，沒說原因', { code: 'AUTH_PERMISSION_DENIED' as ErrorCode }],
    ['伺服器出錯，沒說原因', { code: 'SYSTEM_ERROR' as ErrorCode }],
    ['位置的原因但沒有錯誤碼', { reason: 'folder_required' }],
    ['斷線（什麼都沒有）', {}],
  ])('%s → 一般的「存不了」', (_name, failure) => {
    expect(projectSaveFailureText(t, failure)).toBe(GENERIC);
  });
});
