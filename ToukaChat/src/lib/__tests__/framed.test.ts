/**
 * isFramed（ADR-0337）：網頁是不是被放在框裡（不分來源；和 serve.json 的 frame-ancestors 'none' 一致）。
 * jsdom 的 window.top 不能改寫，所以改寫 window.self 來模擬「自己不是最上層」。
 */
import { describe, it, expect, afterEach } from 'vitest';
import { isFramed } from '../framed';

const original = Object.getOwnPropertyDescriptor(window, 'self');

afterEach(() => {
    if (original) Object.defineProperty(window, 'self', original);
});

describe('isFramed', () => {
    it('最上層的網頁沒被框', () => {
        expect(isFramed()).toBe(false);
    });

    it('自己不是最上層時算被框', () => {
        Object.defineProperty(window, 'self', { configurable: true, get: () => ({}) });
        expect(isFramed()).toBe(true);
    });
});
