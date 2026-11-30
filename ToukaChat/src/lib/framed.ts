/**
 * 網頁是不是被放在框裡（ADR-0337）：不分來源，和正式映像 serve.json 的 frame-ancestors 'none' 一致。
 * 預先產生 HTML 時（沒有 window）一律當作沒被框。
 */
export function isFramed(): boolean {
    return typeof window !== 'undefined' && window.top !== window.self;
}
