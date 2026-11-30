'use client';

import type { ReactNode } from 'react';
import i18n from '@/lib/i18n';
import { isFramed } from '@/lib/framed';

/*
 * 不讓其他網頁把 Touka 框起來騙你點（ADR-0337）。正式映像另由 public/serve.json 回
 * X-Frame-Options 與 frame-ancestors；這一層給 `npm run dev` 等不經過 serve 的情況。
 *
 * 模組載入時就判斷：被框時 React 第一次畫面就只畫提示，AuthProvider 那一層從來不掛上、
 * 不續期、不打任何 API。被框時主控台會出現一次 React 418（和預先產生的 HTML 不同），這是預期的。
 * 不能為了消掉這個錯誤把判斷移到 useEffect 或 useSyncExternalStore：那樣第一輪會照預先產生的
 * HTML 掛上 AuthProvider，被框的那份就會去續期換卡。
 */
const FRAMED = isFramed();

export function FrameGuard({ children }: { children: ReactNode }) {
    if (FRAMED) {
        return (
            <p role="alert" className="m-auto p-6 text-sm text-muted-foreground">
                {i18n.t('app.frame_guard.open_directly')}
            </p>
        );
    }
    return <>{children}</>;
}
