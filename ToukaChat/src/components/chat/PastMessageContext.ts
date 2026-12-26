"use client";

import { createContext, useContext } from 'react';

/** 這一則是往上滑才拿到的舊訊息（ADR-0302 修訂）。 */
export const PastMessageContext = createContext(false);

/** 訊息裡會讓讀屏馬上唸出來的標示用這個給 `role`：舊訊息不給，才不會把以前的事當成剛發生。 */
export const useLiveRole = (role: 'alert' | 'status') => (useContext(PastMessageContext) ? undefined : role);
