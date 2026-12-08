/**
 * 任何一段對話的工作結束就加一：本分頁的串流、別處的串流、心跳都算（工作狀態的來源見 ADR-0300）。
 * SessionActivityProvider 發；形象同步聽（ADR-0351 PR 4），靈魂在別段對話改了形象也跟得上。
 */
import { create } from 'zustand';

export const useWorkEnded = create<{ count: number }>(() => ({ count: 0 }));

export function signalWorkEnded(): void {
  useWorkEnded.setState((state) => ({ count: state.count + 1 }));
}
