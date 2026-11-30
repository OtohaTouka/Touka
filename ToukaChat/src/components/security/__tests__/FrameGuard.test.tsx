/**
 * FrameGuard（ADR-0337）：Touka 網頁被放進任何框裡就不顯示，也不掛上 AuthProvider 那一層，
 * 所以被別的網頁框住時不會續期、不會打任何 API；只顯示一行「請直接用瀏覽器開」。
 * 「有沒有被框」在模組載入時就判斷，所以每個測試重新載入元件。
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, cleanup } from '@testing-library/react';
import React, { useEffect } from 'react';

const framed = vi.hoisted(() => ({ value: false }));

vi.mock('@/lib/framed', () => ({ isFramed: () => framed.value }));
vi.mock('@/lib/i18n', () => ({ default: { t: (key: string) => key } }));

const rendered = vi.fn();
const mounted = vi.fn();

// 扮演 AuthProvider：掛上後就會續期（打 API），所以「沒掛上」就代表沒打 API
function Inner() {
    rendered();
    useEffect(() => {
        mounted();
    }, []);
    return <p>inner app</p>;
}

async function loadGuard(isFramed: boolean) {
    vi.resetModules();
    framed.value = isFramed;
    return (await import('../FrameGuard')).FrameGuard;
}

beforeEach(() => {
    rendered.mockClear();
    mounted.mockClear();
});

afterEach(() => {
    cleanup();
});

describe('FrameGuard', () => {
    it('被框住時只顯示提示，裡面的東西不畫、不掛上、不打 API', async () => {
        const FrameGuard = await loadGuard(true);
        render(<FrameGuard><Inner /></FrameGuard>);

        expect(screen.getByRole('alert').textContent).toBe('app.frame_guard.open_directly');
        expect(screen.queryByText('inner app')).toBeNull();
        expect(rendered).not.toHaveBeenCalled();
        expect(mounted).not.toHaveBeenCalled();
    });

    it('沒被框時照常顯示', async () => {
        const FrameGuard = await loadGuard(false);
        render(<FrameGuard><Inner /></FrameGuard>);

        expect(screen.getByText('inner app')).toBeTruthy();
        expect(screen.queryByRole('alert')).toBeNull();
        expect(mounted).toHaveBeenCalledTimes(1);
    });
});
