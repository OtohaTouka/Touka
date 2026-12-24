"use client";
/**
 * 對話清單的 Virtuoso Footer（ADR-0343 PR 4）。元件本身固定，值從 context 拿：Footer 每次換成新的函式，
 * Virtuoso 就會把它重新掛上（停靠列的狀態跟著重來）。
 */
import { createContext, Fragment, useContext, useRef } from 'react';
import { cn } from '@/lib/utils';
import { AwayPermitDock } from './AwayPermitDock';
import { BackgroundCommandsDock } from './BackgroundCommandsDock';
import { PresenceReminder } from './PresenceReminder';
import { TaskListDock } from './TaskListDock';
import { WaitingListDock } from './WaitingListDock';

interface ChatFooterValue {
  sessionId: string;
  lastUserMessageId: string | null;
  isIDE?: boolean;
  revision?: string;
  incognito: boolean;
  /** 輸入框上方的固定位置（ADR-0374）；還沒畫好是 null。 */
  noticeArea: HTMLElement | null;
}

export const ChatFooterContext = createContext<ChatFooterValue>({
  sessionId: '', lastUserMessageId: null, incognito: false, noticeArea: null,
});

export function ChatFooter() {
  const { sessionId, lastUserMessageId, isIDE, revision, incognito, noticeArea } = useContext(ChatFooterContext);
  const docks = useRef<HTMLDivElement>(null);
  /** 只接住掉了的焦點：按的那顆已經不見，或還停用著、馬上不見。人已經在別處（例如正在打字）就不動。 */
  const refocus = () => {
    if (document.activeElement?.matches('body, :disabled')) docks.current?.focus({ preventScroll: true });
  };
  return (
    <div className="flex flex-col gap-4">
      {sessionId && (
        <div ref={docks} tabIndex={-1} className={cn('flex flex-col gap-2', isIDE ? 'px-3' : 'px-6')}>
          <TaskListDock sessionId={sessionId} lastUserMessageId={lastUserMessageId} />
          <BackgroundCommandsDock sessionId={sessionId} />
          {incognito ? <PresenceReminder sessionId={sessionId} noticeArea={noticeArea} /> : (
            <Fragment key={sessionId}>
              <WaitingListDock sessionId={sessionId} revision={revision} refocus={refocus} />
              <AwayPermitDock sessionId={sessionId} revision={revision} noticeArea={noticeArea} refocus={refocus} />
            </Fragment>
          )}
        </div>
      )}
      <div className="h-8 w-full" />
    </div>
  );
}
