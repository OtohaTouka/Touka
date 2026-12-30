import { describe, it, expect } from 'vitest';
import {
  envSaveError, getCollisionMessage, getConfigProblem, getErrorMessage,
} from '../error_handler';

// C2（soul-crud repair）：ToukaException 的實際 wire 形狀是 FastAPI 再包一層 detail —
// {"detail": {"code","id","message","i18n"}}。修復前 getErrorMessage 只在頂層找 id，
// 巢內永遠匹配不到 SSOT → toast 直接吐 JSON.stringify(detail) 原始 JSON（使用者在
// SoulStudio 看到的就是這個）。本檔鎖住「巢狀 detail 也要對映到 SSOT/i18n」。

const toukaResponse = (code: string, id: number, message: string, i18nKey: string, status = 500) =>
  new Response(
    JSON.stringify({ detail: { code, id, message, i18n: i18nKey } }),
    { status, headers: { 'Content-Type': 'application/json' } },
  );

describe('getErrorMessage — ToukaException nested detail mapping', () => {
  it('maps SOUL_ALREADY_EXISTS (nested detail) to a human message, not raw JSON', async () => {
    const res = toukaResponse(
      'SOUL_ALREADY_EXISTS', 1401, 'Soul already exists', 'error.soul.already_exists', 409,
    );
    const msg = await getErrorMessage(res, 'CONFIG_SAVE_FAILED');
    expect(msg).not.toContain('{'); // 不得是 JSON.stringify(detail)
    expect(msg).toMatch(/靈魂已存在|Soul already exists/);
  });

  it('maps SOUL_WRITE_FAILED (nested detail) to a human message', async () => {
    const res = toukaResponse(
      'SOUL_WRITE_FAILED', 1407, 'Failed to persist soul files', 'error.soul.write_failed',
    );
    const msg = await getErrorMessage(res, 'CONFIG_SAVE_FAILED');
    expect(msg).not.toContain('{');
    expect(msg).toMatch(/靈魂檔案寫入失敗|Failed to persist soul files/);
  });

  it('falls back to nested message for a code the frontend SSOT does not know', async () => {
    const res = toukaResponse('FUTURE_CODE', 99999, 'Something specific happened', 'error.future');
    const msg = await getErrorMessage(res, 'SYSTEM_ERROR');
    expect(msg).toBe('Something specific happened'); // 優雅退路：巢內人類可讀 message，非 JSON
  });

  it('keeps supporting the legacy top-level id shape (regression)', async () => {
    const res = new Response(
      JSON.stringify({ id: 1401, msg: 'Soul already exists' }),
      { status: 409, headers: { 'Content-Type': 'application/json' } },
    );
    const msg = await getErrorMessage(res, 'CONFIG_SAVE_FAILED');
    expect(msg).toMatch(/靈魂已存在|Soul already exists/);
  });

  it('keeps returning plain string detail as-is (regression)', async () => {
    const res = new Response(JSON.stringify({ detail: 'plain failure' }), {
      status: 400, headers: { 'Content-Type': 'application/json' },
    });
    expect(await getErrorMessage(res, 'SYSTEM_ERROR')).toBe('plain failure');
  });
});

describe('Auto reviewer error codes 1118–1120 have translations (ADR-0246 U2c-6)', () => {
  it('errorMsg returns the zh-TW text, not the English fallback', async () => {
    const { errorMsg } = await import('../error_handler');
    expect(errorMsg('AUTO_REVIEW_DENIED')).toBe('Auto 審查員拒絕了這個動作');
    expect(errorMsg('AUTO_REVIEW_HEADLESS_TERMINAL')).toBe('無人在場時，Auto 模式不跑終端指令');
    expect(errorMsg('AUTO_REVIEW_UNAVAILABLE')).toBe('這個動作需要人決定，但目前沒有人在場');
  });

  it('en has the same keys', async () => {
    const en = (await import('@/locales/en/translation.json')).default;
    expect(en.error.auth.auto_review_denied).toBe('The Auto reviewer refused this action');
    expect(en.error.auth.auto_review_headless_terminal).toBe('Terminal commands do not run in Auto mode while no one is present');
    expect(en.error.auth.auto_review_unavailable).toBe('This action needs a human decision and no one is present');
  });
});

describe('getConfigProblem — 換了去處要重填金鑰（ADR-0361 決定 14 修訂）', () => {
  const refused = (extra: object = {}) => new Response(JSON.stringify({ detail: {
    code: 'SECRET_REENTRY_REQUIRED', id: 1314, message: 'x', ...extra,
  } }), { status: 409 });

  it('後端給了名稱：訊息說出是哪幾個，名稱照原樣顯示', async () => {
    const msg = await getConfigProblem(refused({ names: 'My <API> & Co, 第二個' }));
    expect(msg).toBe('「My <API> & Co, 第二個」的網址、名稱或程式和原本的不同，'
      + '存好的金鑰不會自動跟過去。請把金鑰重新填一次再存；'
      + '如果你沒有改這些，請重新整理頁面再試。這次沒有存檔。');
  });

  const NO_NAMES = [{}, { names: '' }, { names: ['a'] }];
  it.each(NO_NAMES)('沒有名稱（%o）：用一般訊息，不是代碼', async (extra) => {
    expect(await getConfigProblem(refused(extra)))
      .toBe('網址、名稱或程式改了，存好的金鑰不會自動跟過去。'
        + '請把金鑰重新填一次再存。這次沒有存檔。');
  });

  it('英文也有這兩句', async () => {
    const en = (await import('@/locales/en/translation.json')).default;
    expect(en.error.config.secret_reentry).toContain('Nothing was saved');
    expect(en.error.config.secret_reentry_for).toContain('{{names}}');
  });
});

describe('getConfigProblem — 讀不懂的是哪一種檔', () => {
  const unreadable = (file: string) => getConfigProblem(new Response(JSON.stringify({ detail: {
    code: 'CONFIG_UNREADABLE', id: 1313, message: 'x', file, where: 'top level',
  } }), { status: 409 }));

  it('一般設定檔可以移走重建；範本不行，不能叫人移走', async () => {
    expect(await unreadable('server_config.json')).toContain('把它移到別處再重開 Touka，會從範本重建');
    const template = await unreadable('skill_catalog.json.example');
    expect(template).toContain('「skill_catalog.json.example」讀不懂（位置：top level）');
    expect(template).toContain('不要只是把它移走');
    expect(template).not.toContain('會從範本重建');
  });

  it('英文也有', async () => {
    const en = (await import('@/locales/en/translation.json')).default;
    expect(en.error.config.template_unreadable_at).toContain('Do not just move it away');
  });
});

describe('envSaveError — 存檔被拒時的說明', () => {
  const refusedList = { detail: [{ type: 'value_error', input: 'made-up-secret' }] };

  it('清單：沒另外給字時說 .env 的規則', () => {
    const said = envSaveError(refusedList, '失敗');
    expect(said).toBe('值不能有 $、空白後面的 #、換行，不能用引號或「# 」開頭，'
      + '前後也不能有全形空白之類的特殊空白，所以沒有存檔。');
  });

  it('清單：不是寫 .env 的地方給自己的字，兩種都不帶出送出的值', () => {
    expect(envSaveError(refusedList, '失敗', '建立失敗')).toBe('建立失敗');
  });

  it('不是清單：第三個字不影響', () => {
    expect(envSaveError({ detail: { message: '原因' } }, '失敗', '建立失敗')).toBe('原因');
    expect(envSaveError(null, '失敗', '建立失敗')).toBe('失敗');
  });

  it('英文的規則也有特殊空白那一句', async () => {
    const en = (await import('@/locales/en/translation.json')).default;
    expect(en.error.config.value_rejected).toContain('full-width');
  });
});

describe('getCollisionMessage — 建立時撞名要說出撞到哪個 ID', () => {
  it('AGENT_ID_COLLECTION_COLLISION 帶出 collides_with', async () => {
    const res = new Response(JSON.stringify({ detail: {
      code: 'AGENT_ID_COLLECTION_COLLISION', id: 1416, message: 'x',
      i18n: 'error.agent_id.collection_collision', collides_with: 'zz_taken',
    } }), { status: 409 });
    const msg = await getCollisionMessage(res);
    expect(msg).toContain('zz_taken');
    expect(await res.json()).toBeDefined(); // 讀 clone，不消耗原 body
  });

  it('其他錯誤碼回 undefined，交給一般訊息', async () => {
    const res = new Response(JSON.stringify({ detail: { code: 'SOUL_ALREADY_EXISTS', id: 1401 } }), { status: 409 });
    expect(await getCollisionMessage(res)).toBeUndefined();
  });
});
