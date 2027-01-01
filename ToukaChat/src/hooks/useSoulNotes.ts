"use client";
import { useCallback, useEffect, useRef, useState } from 'react';
import { fetchTouka, getActiveProxyUrl } from '@/lib/connections';
import { getResponseErrorCode, logSSOTError } from '@/lib/error_handler';
import type { ErrorCode } from '@/lib/error_codes';
import type { SoulNoteAction, SoulNotes } from '@/lib/types';

/** `failed`：讀不到，不是沒有記。 */
type Read = { page: SoulNotes | null; failed: boolean; code?: ErrorCode };
/** 他剛按的那一件；有 `wrong` 是沒做成，和為什麼。 */
type Pressed = { id: string; wrong?: 'act_failed' | 'changed_meanwhile'; code?: ErrorCode };

async function ask(path: string, init?: RequestInit): Promise<Read> {
    try {
        const res = await fetchTouka(getActiveProxyUrl(), `/v1/ui/soul-notes/${path}`, init);
        if (res.ok) return { page: (await res.json()) as SoulNotes, failed: false };
        logSSOTError(new Error(`HTTP ${res.status}`), 'useSoulNotes');
        return { page: null, failed: true, code: await getResponseErrorCode(res) };
    } catch (error) {
        logSSOTError(error, 'useSoulNotes');
        return { page: null, failed: true };
    }
}

/** 這個靈魂記得他的事（ADR-0403）：讀一整頁、收起來、放回；做完換成伺服器回的整頁。 */
export function useSoulNotes(soul: string) {
    const [read, setRead] = useState<Read>({ page: null, failed: false });
    const [busy, setBusy] = useState<string | null>(null); // 正在做的那一件；一次只做一件
    const [pressed, setPressed] = useState<Pressed | null>(null);
    const newest = useRef(0); // 只收最後一次讀的，晚到的舊結果不蓋掉新的

    const load = useCallback(async () => {
        newest.current += 1;
        const turn = newest.current;
        const next = await ask(encodeURIComponent(soul));
        if (turn === newest.current) setRead(next);
        return next;
    }, [soul]);

    useEffect(() => { void load(); }, [load]);
    const retry = () => { setRead({ page: null, failed: false }); return load(); };

    const act = async (id: string, action: SoulNoteAction['action']) => {
        if (busy) return;
        setBusy(id);
        setPressed(null);
        const path = `${encodeURIComponent(soul)}/${encodeURIComponent(id)}`;
        const { page, code } = await ask(path, { method: 'POST', body: JSON.stringify({ action }) });
        if (page) setRead({ page, failed: false });
        // 沒收到回應、做完才出錯的，不知道有沒有做成：看現在是什麼樣子
        const now = page ?? (await load()).page;
        const part = now?.notes.flatMap((note) => note.parts).find((one) => one.id === id);
        const done = page !== null || part?.state.startsWith('away') === (action === 'put_away');
        const why = code === 'RESOURCE_NOT_FOUND' ? 'changed_meanwhile' : 'act_failed';
        setBusy(null);
        setPressed(done ? { id } : { id, wrong: why, code });
    };

    return { ...read, busy, pressed, retry, act };
}
