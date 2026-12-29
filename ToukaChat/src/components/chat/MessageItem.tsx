"use client";

import React from 'react';
import { useTranslation } from "react-i18next";
import Image from 'next/image';
import { cn } from "@/lib/utils";
import { Button } from '@/components/ui/button';
import {
  Copy, Edit, Delete, RefreshCcw, ThumbsUp, ThumbsDown, FileText
} from 'lucide-react';
import { formatBytes } from '@/lib/chat/uploadClassify';
import { ToolStepTracker } from "./ToolStepTracker";
import { ReplyTimeline } from "./ReplyTimeline";
import { InterjectionMarker } from "./InterjectionMarker";
import { AgentActivityStrip } from "./AgentActivityStrip";
import { ProviderWaitNotice } from "@/components/chat/ProviderWaitNotice";
import { PROVIDER_WAIT_KIND } from "@/lib/chat/providerWait";
import { RunningSubagentsBar } from "./RunningSubagentsBar";
import { GenerationFailedNotice } from "./GenerationFailedNotice";
import { ContinuePromptMarker, InterruptedTurnNotice } from "./InterruptedTurnNotice";
import { BranchSwitcher } from "./BranchSwitcher";
import { DeliveryFailedNotice } from "./DeliveryFailedNotice";
import { TurnNoticeList } from "./TurnNoticeList";
import { TurnChangesCard } from "./TurnChangesCard";
import { EmotionMarker } from "./EmotionMarker";
import { CodeBlock } from "./CodeBlock";
import { GENERATION_FAILURE_KIND, TURN_SPEND_KIND } from '@/hooks/useProgress';
import { ThinkingFold } from "./ThinkingFold";
import { MessageNode, TreeHistory } from '@/lib/tree_history';
import { hasTimeline } from '@/lib/chat/replyTimeline';
import { splitNotices } from '@/lib/chat/turnNotices';
import { GROUP_CHAT_ID } from '@/lib/chat/messageNavigation';
import { canContinue, danglingContinue, isContinuePrompt } from '@/lib/chat/interruptedTurn';
import { useTheme } from "@/lib/ThemeContext";
import { toEpochMs } from "@/lib/time_utils";
import { SafeMarkdown } from "@/components/markdown/SafeMarkdown";
import { MARKDOWN_BLOCK_COMPONENTS } from "@/components/markdown/markdownBlockComponents";

// 回覆文字框：區塊之間固定間距；段落自己保留換行（UX 規則，見 MARKDOWN_BLOCK_COMPONENTS）；
// 英文單字不拆成兩行，只有一個字長到放不下時才斷（如很長的網址）
const REPLY_TEXT_CLASS = "prose dark:prose-invert max-w-none wrap-anywhere leading-relaxed space-y-3";

/** react-markdown 傳的 hast 節點裡只用得到區塊的起點（記住展開狀態用）。 */
type CodeNode = { position?: { start?: { offset?: number } } };

interface MessageItemProps {
  msg: MessageNode;
  history: TreeHistory;
  isSending: boolean;
  isIDE: boolean;
  editingMessageId: string | null;
  setEditingMessageId: (id: string | null) => void;
  editValue: string;
  setEditValue: (val: string) => void;
  handleCopy: (text: string) => void;
  handleEditMessage: (id: string, text: string, openedWith: string) => void;
  /** 打開編輯框時看到的原文（ADR-0357）；放在清單上，捲出畫面再回來也還在。 */
  openedWith: React.RefObject<string>;
  handleDeleteMessage: (id: string) => void;
  handleRegenerate: (id: string) => void;
  handleSwitchMessage: (id: string) => void;
  handleApplyCode: (code: string, lang?: string) => Promise<boolean>;
  /** HAX G15：此訊息目前的回饋狀態（讚/倒讚）。 */
  feedback?: { type: string; reason?: string | null } | null;
  /** HAX G15：送出/切換/撤回回饋（type='none' 為撤回）。 */
  onFeedback?: (id: string, type: 'up' | 'down' | 'none', reason?: string) => void;
  /** HAX G15：倒讚時請求填寫原因（開啟原因彈窗）。 */
  onRequestDislike?: (id: string) => void;
  /** 舊家（ADR-0306）：只能看。改內容、切分支都不會存進去，畫面會和存檔不一致。 */
  readOnly?: boolean;
  /** 群聊（chat-readability A2）：回覆是幾位成員的段落，照舊分泡泡、工具放最後，不照位置穿插。 */
  groupChat?: boolean;
  /** 最新一則回覆（chat-readability A2 PR B）：上方顯示這段對話還在跑的子代理。 */
  showRunningSubagents?: boolean;
  /** 正在串流的那則回覆（ADR-0348）：還沒寫完，不顯示情緒小標記。 */
  streamingReply?: boolean;
  /** 按「繼續」（ADR-0367）：被打斷那則，或沒開始的提示那則。 */
  handleContinue?: (id: string) => void;
}

export const MessageItem = React.memo(({
  msg, history, isSending, isIDE,
  editingMessageId, setEditingMessageId, editValue, setEditValue,
  handleCopy, handleEditMessage, openedWith, handleDeleteMessage,
  handleRegenerate, handleSwitchMessage, handleApplyCode,
  feedback, onFeedback, onRequestDislike, readOnly = false, groupChat = false, showRunningSubagents = false,
  streamingReply = false, handleContinue
}: MessageItemProps) => {
  const { t } = useTranslation();
  // 外觀打磨包：密度（聊天間距）與泡泡樣式（圓角/方角）。IDE 模式維持自身緊湊樣式不受密度影響。
  const { density, bubbleStyle } = useTheme();
  const compact = !isIDE && density === 'compact';
  const square = bubbleStyle === 'square';
  const parent = msg.parentId ? history.messages[msg.parentId] : null;

  const normalizeAgentId = React.useCallback((name: string): string => {
    const lower = name.toLowerCase();
    const mapping: Record<string, string> = {
      '愛麗絲': 'alice',
      '小愛': 'alice',
      '薔薇': 'rose',
      '琥珀': 'amber',
      '除錯': 'debugagent',
      '偵錯': 'debugagent'
    };
    return mapping[lower] || lower;
  }, []);

  // 依賴不放 t：換語言時區塊不重新掛載（CodeBlock 自己翻譯）
  const markdownComponents = React.useMemo(() => ({
    ...MARKDOWN_BLOCK_COMPONENTS,
    pre({ children }: { children?: React.ReactNode }) { return <>{children}</>; },
    // react-markdown 會傳 `node`（hast 節點），不能跟著 props 展開到 <code> 上
    code({ className, children, node, ...props }: React.ComponentPropsWithoutRef<'code'> & { node?: CodeNode }) {
      const isBlock = Boolean(className) || String(children).includes('\n');
      if (!isBlock) {
        return <code className={cn("bg-muted px-1 rounded text-primary font-bold", className)} {...props}>{children}</code>;
      }
      const offset = node?.position?.start?.offset;
      return (
        <CodeBlock
          code={String(children).replace(/\n$/, '')}
          language={/language-(\w+)/.exec(className || '')?.[1]}
          className={className}
          foldKey={offset === undefined ? undefined : `${msg.id}:${offset}`}
          onCopy={handleCopy}
          onApply={isIDE ? handleApplyCode : undefined}
        >
          {children}
        </CodeBlock>
      );
    }
  }), [handleCopy, handleApplyCode, isIDE, msg.id]);
  // 晚一點才接回的回覆存的是那一輪開始的時間，圖是在步驟裡畫的：取最晚的（ADR-0392）。還在寫的回覆沒有
  const savedAt = toEpochMs(msg.timestamp);
  const writtenAt = savedAt && Math.max(savedAt, ...(msg.steps ?? []).map(step => step.finishedAt ?? 0));
  const renderReplyText = React.useCallback((text: string) => (
    <div className={REPLY_TEXT_CLASS} style={{ fontSize: 'inherit' }}>
      <SafeMarkdown components={markdownComponents} writtenAt={writtenAt}>
        {text}
      </SafeMarkdown>
    </div>
  ), [markdownComponents, writtenAt]);
  // chat-readability A2：有位置的工具步驟才照順序穿插（群聊、舊資料照舊版面）。群聊看這段對話的模型，
  // 也看這則回覆自己的發言者（換成單一靈魂之後，之前群聊寫的回覆照樣不穿插）
  const writtenByGroup = (msg.name ?? '').toLowerCase() === GROUP_CHAT_ID.toLowerCase();
  const timeline = msg.role === 'assistant' && !groupChat && !writtenByGroup && hasTimeline(msg.steps);
  // 對到工具列的灰字掛在那一列（被擋下的原因看得到），不在下面重複列；新舊版面、群聊都一樣
  const stepIds = React.useMemo(
    () => (msg.role === 'assistant' && msg.steps?.length ? new Set(msg.steps.map(step => step.id)) : undefined),
    [msg.role, msg.steps],
  );
  const stepNotes = React.useMemo(
    () => (stepIds ? splitNotices(msg.notices ?? [], stepIds).byStep : undefined),
    [stepIds, msg.notices],
  );
  const siblings = parent 
    ? parent.childrenIds 
    : Object.keys(history.messages).filter(id => !history.messages[id].parentId && history.messages[id].role === 'user');
  const currentBranchIdx = siblings.indexOf(msg.id);

  // 安全刪除判斷：葉節點（最後一則）或有平行分支（可剪取）才允許刪除
  const isLeaf = msg.childrenIds.length === 0;
  const hasSiblings = siblings.length > 1;
  const canDelete = isLeaf || hasSiblings;
  // 「繼續」（ADR-0367）：群聊、舊家、送出中都不給按；伺服器在交易裡再驗一次
  const mayContinue = !!handleContinue && !groupChat && !readOnly && !isSending;
  const interrupted = msg.role === 'assistant' && msg.interrupted === true;
  const saysStopped = msg.notices?.some(notice => notice.kind === 'interrupted');  // 心跳、SNS 被停時的小提示

  const switchTo = (id: string) => { // 改的字已經送出成另一個版本：切回原本那則時收起編輯框（沒送成的字留在框裡）
    if (id === editingMessageId && siblings.some(one => history.messages[one].content === editValue)) setEditingMessageId(null);
    handleSwitchMessage(id);
  };
  const branchSwitcher = !readOnly && hasSiblings
    ? <BranchSwitcher siblings={siblings} index={currentBranchIdx} onSwitch={switchTo} /> : null;

  if (isContinuePrompt(history, msg.id)) {
    const retry = mayContinue && history.currentId === msg.id && danglingContinue(history);
    return <ContinuePromptMarker retry={retry} onContinue={() => handleContinue?.(msg.id)} branch={branchSwitcher} />;
  }

  return (
    <div className={cn(
      "flex flex-col gap-2 group/msg w-full min-w-0",
      msg.role === "user" ? "items-end" : "items-start",
      isIDE ? "gap-1" : compact ? "gap-3" : "gap-6"
    )}>
      {interrupted && (
        <InterruptedTurnNotice steps={msg.steps} endedBy={msg.endedBy} spend={msg.progress?.[TURN_SPEND_KIND]}
          onContinue={() => handleContinue?.(msg.id)}
          showContinue={mayContinue && !writtenByGroup && canContinue(history, msg.id)} showHint={isLeaf && !readOnly} />
      )}
      <div className={cn("flex flex-col gap-1 w-full min-w-0", msg.role === "user" ? "items-end" : "items-start")}>
        <div
          className={cn(
            "leading-relaxed shadow-sm min-w-0 break-words",
            square ? "rounded-md" : "rounded-2xl",
            msg.role === "user"
              ? cn("bg-primary-button text-white", !square && "rounded-tr-none")
              : cn("bg-muted/30 dark:bg-bubble-bg border border-border", !square && "rounded-tl-none"),
            isIDE ? "max-w-[92%] px-3 py-2" : compact ? "max-w-[80%] px-3 py-2" : "max-w-[80%] px-4 py-3"
          )}
          style={{ fontSize: 'var(--chat-font-size)', overflowWrap: 'anywhere' }}
        >
          {msg.attachment && msg.attachment.type === "image" && (
            <div className="mb-3 max-w-sm rounded-xl overflow-hidden border border-border shadow-sm bg-card">
              <Image
                src={msg.attachment.url}
                alt="Uploaded"
                width={800}
                height={600}
                className="w-full h-auto"
                unoptimized
              />
            </div>
          )}
          {msg.attachment && msg.attachment.type !== "image" && msg.attachment.name && (
            <div className="mb-3 inline-flex items-center gap-2 max-w-xs rounded-lg border border-border bg-card/60 px-3 py-2">
              <FileText size={16} className="text-muted-foreground shrink-0" />
              <div className="min-w-0">
                <div className="text-xs font-medium truncate">{msg.attachment.name}</div>
                {typeof msg.attachment.size === "number" && (
                  <div className="text-xs text-muted-foreground">{formatBytes(msg.attachment.size)}</div>
                )}
              </div>
            </div>
          )}
          
          {editingMessageId === msg.id && !readOnly ? (
            <div className="flex flex-col gap-3 w-full">
              <textarea 
                value={editValue} 
                onChange={e => setEditValue(e.target.value)}
                className="w-full bg-muted border border-input rounded-xl p-4 text-foreground focus:ring-2 focus:ring-primary focus:outline-none h-40 resize-none"
                style={{ fontSize: 'var(--chat-font-size)' }}
                autoFocus
              />
              <div className="flex justify-end gap-3">
                <Button variant="ghost" size="sm" onClick={() => setEditingMessageId(null)} className="font-bold">{t('chat.message_item.cancel')}</Button>
                <Button size="sm" disabled={isSending || !editValue.trim()} onClick={() => {
                  handleEditMessage(msg.id, editValue, openedWith.current);
                  if (msg.role !== 'user') setEditingMessageId(null); // 就地改，這一則還在畫面上
                }} className="bg-card text-primary hover:bg-accent font-bold px-6">
                  {msg.role === 'user' ? t('chat.message_item.save_and_resend') : t('chat.message_item.save_edit')}
                </Button>
              </div>
            </div>
          ) : (
            <div className="flex flex-col gap-2">
              {msg.role === 'assistant' && showRunningSubagents && <RunningSubagentsBar />}
              {/* ADR-0152 思考摺疊：思考在正文之前（時序＝模型實際產出順序）、預設收合；
                  串流中正文未開始 → 「思考中…」動態標題。 */}
              {msg.role === 'assistant' && msg.thinking && (
                <ThinkingFold thinking={msg.thinking} isThinking={isSending && !msg.content} />
              )}
              {timeline ? (
                // chat-readability A2：文字和工具照實際順序穿插；舊資料（沒有位置）照舊版面
                <ReplyTimeline content={msg.content || ""} steps={msg.steps ?? []} notes={stepNotes} renderText={renderReplyText} />
              ) : msg.role === 'assistant' && (msg.content || "").includes("**【") ? (
                <div className="space-y-4">
                  {(msg.content || "").split(/\n---\n/).map((part, pi) => {
                    const modelMatch = part.match(/\*\*【(.*?)】\*\*：/);
                    const modelName = modelMatch ? modelMatch[1] : null;
                    const cleanContent = modelName ? part.replace(/\*\*【.*?】\*\*：/, '').trim() : part.trim();
                    
                    if (!cleanContent) return null;

                    const normalizedId = modelName ? normalizeAgentId(modelName) : "";

                    return (
                      <div key={pi} className={cn(
                        "p-4 rounded-xl border border-border/50 bg-bubble-bg relative group/bubble transition-all hover:border-primary/30 shadow-sm",
                        modelName && "pt-8"
                      )}>
                        {modelName && (
                          <div 
                            className="absolute top-2 left-4 text-xs font-black uppercase tracking-widest px-2 py-0.5 rounded-full border"
                            style={{ 
                              color: `var(--color-agent-${normalizedId}, var(--primary))`,
                              backgroundColor: `var(--color-agent-${normalizedId}-accent, color-mix(in srgb, var(--primary) 10%, transparent))`,
                              borderColor: `var(--color-agent-${normalizedId}, var(--primary))`,
                              opacity: 0.8
                            }}
                          >
                            {modelName}
                          </div>
                        )}
                        <div className={REPLY_TEXT_CLASS} style={{ fontSize: 'inherit' }}>
                          <SafeMarkdown components={markdownComponents} writtenAt={writtenAt}>
                            {cleanContent}
                          </SafeMarkdown>
                        </div>
                      </div>
                    );
                  })}
                </div>
              ) : (
                renderReplyText(msg.content)
              )}
              {msg.role === 'assistant' && msg.replacedContent && (
                <ThinkingFold thinking={msg.replacedContent} title={t('chat.message_item.original_reply')} />
              )}
              {msg.role === 'assistant' && msg.generationFailed && !interrupted && (
                <GenerationFailedNotice messageId={msg.id} failure={msg.progress?.[GENERATION_FAILURE_KIND]} />
              )}
              {msg.role === 'assistant' && msg.generationStopped && !streamingReply && !saysStopped && (
                <p className="text-sm text-muted-foreground">{t('chat.message_item.generation_stopped')}</p>
              )}
              {msg.role === 'assistant' && msg.deliveryFailed === true && (
                <DeliveryFailedNotice platform={msg.deliveryPlatform} />
              )}
              {streamingReply && !interrupted && !msg.generationFailed && (
                <ProviderWaitNotice wait={msg.progress?.[PROVIDER_WAIT_KIND]} />
              )}
              {msg.role === 'assistant' && msg.progress && (
                <AgentActivityStrip progress={msg.progress} ended={msg.generationStopped || msg.generationFailed} />
              )}
              {!timeline && msg.role === 'assistant' && msg.steps && msg.steps.length > 0 && (
                <ToolStepTracker steps={msg.steps} notes={stepNotes} />
              )}
              {msg.role === 'assistant' && msg.notices && msg.notices.length > 0 && (
                <TurnNoticeList notices={msg.notices} stepIds={stepIds} />
              )}
              {msg.role === 'assistant' && !streamingReply && <EmotionMarker content={msg.content || ''} />}
              {msg.role === 'assistant' && msg.changedFiles !== undefined && <TurnChangesCard changed={msg.changedFiles} />}
              {msg.role === 'assistant' && (msg.interjections?.length || msg.interruptions?.length) ? (
                <InterjectionMarker interjections={msg.interjections ?? []} interruptions={msg.interruptions} />
              ) : null}
            </div>
          )}
        </div>

        <div className={cn(
          "flex items-center gap-1 mt-1 opacity-0 group-hover/msg:opacity-100 transition-opacity", 
          msg.role === 'user' ? 'flex-row-reverse' : 'flex-row'
        )}>
          <span className="text-xs font-bold text-muted-foreground uppercase tracking-widest px-1">
            {msg.role === "user" ? "You" : "Touka AI"}
          </span>
          
          {/* WCAG 2.5.8（A4）：訊息操作鈕點擊區 ≥24px（p-1.5×2 + icon12 = 24） */}
          {!isSending && (editingMessageId !== msg.id || readOnly) && (
            <>
              <button onClick={() => handleCopy(msg.content)} className="p-1.5 text-muted-foreground hover:text-primary rounded-md" title={t('chat.message_item.copy')}>
                <Copy size={12} />
              </button>
              {!readOnly && <button onClick={() => { openedWith.current = msg.content; setEditingMessageId(msg.id); setEditValue(msg.content); }} className="p-1.5 text-muted-foreground hover:text-primary rounded-md" title={t('chat.message_item.edit')}>
                <Edit size={12} />
              </button>}
              {!readOnly && msg.role === 'assistant' && (
                <button onClick={() => handleRegenerate(msg.id)} className="p-1.5 text-muted-foreground hover:text-primary rounded-md" title={t('chat.message_item.regenerate')}>
                  <RefreshCcw size={12} />
                </button>
              )}
              {/* HAX G15：細粒度回饋（讚/倒讚＋倒讚原因）。再點同鍵＝撤回。 */}
              {msg.role === 'assistant' && onFeedback && (
                <>
                  <button
                    onClick={() => onFeedback(msg.id, feedback?.type === 'up' ? 'none' : 'up')}
                    aria-label={t('chat.message_item.thumbs_up')}
                    aria-pressed={feedback?.type === 'up'}
                    title={t('chat.message_item.helpful')}
                    className={cn(
                      "p-1.5 rounded-md transition-colors",
                      feedback?.type === 'up' ? "text-primary" : "text-muted-foreground hover:text-primary"
                    )}
                  >
                    <ThumbsUp size={12} />
                  </button>
                  <button
                    onClick={() => feedback?.type === 'down' ? onFeedback(msg.id, 'none') : onRequestDislike?.(msg.id)}
                    aria-label={t('chat.message_item.thumbs_down')}
                    aria-pressed={feedback?.type === 'down'}
                    title={t('chat.message_item.needs_improvement')}
                    className={cn(
                      "p-1.5 rounded-md transition-colors",
                      feedback?.type === 'down' ? "text-status-error" : "text-muted-foreground hover:text-status-error"
                    )}
                  >
                    <ThumbsDown size={12} />
                  </button>
                </>
              )}
              {!readOnly && canDelete && (
                <button onClick={() => handleDeleteMessage(msg.id)} className="p-1.5 text-muted-foreground hover:text-status-error rounded-md" title={t('chat.message_item.delete_message_and_subsequent')}>
                  <Delete size={12} />
                </button>
              )}
            </>
          )}

          {branchSwitcher}
        </div>
      </div>
    </div>
  );
});

// 設置顯示名稱以利於除錯
MessageItem.displayName = "MessageItem";
