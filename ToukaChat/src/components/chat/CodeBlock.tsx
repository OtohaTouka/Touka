"use client";

import React from 'react';
import { useTranslation } from "react-i18next";
import { Copy, Play, Check, Loader2, ChevronDown, ChevronUp } from 'lucide-react';
import { cn } from "@/lib/utils";
import { foldCode, rememberExpanded, wasExpanded } from '@/lib/chat/codeFold';

interface CodeBlockProps {
  /** 全文（去掉結尾換行）：複製、套用用這份。 */
  code: string;
  /** react-markdown 給的原文：不收起時照原樣畫。 */
  children: React.ReactNode;
  language?: string;
  className?: string;
  /** 記住展開狀態用（訊息 id 加區塊位置，不含內容）；沒有就不記。 */
  foldKey?: string;
  onCopy: (text: string) => void;
  /** 套用到專案：只有 VS Code 裡有，沒給就不顯示按鈕。 */
  onApply?: (code: string, language?: string) => Promise<boolean>;
}

/** 對話裡的程式碼區塊（codeblock-collapse）：很長的預設只顯示開頭幾行，複製、套用一律用全文。 */
export function CodeBlock({ code, children, language, className, foldKey, onCopy, onApply }: CodeBlockProps) {
  const { t } = useTranslation();
  const fold = foldCode(code);
  const [expanded, setExpanded] = React.useState(() => foldKey !== undefined && wasExpanded(foldKey));
  const preId = React.useId();

  // 收起時不另外捲動：自己捲會和 Virtuoso 量高度後的修正互相拉扯。已知限制：從很長的展開區塊底下收起時，
  // 畫面停在區塊後面的內容（Virtuoso 關掉了瀏覽器的捲動錨定）
  const toggle = () => {
    if (foldKey !== undefined) rememberExpanded(foldKey, !expanded);
    setExpanded(!expanded);
  };

  return (
    <div className="group/code relative my-4 rounded-xl overflow-hidden border border-border bg-muted/20 dark:bg-bubble-bg shadow-sm">
      <div className="flex items-center justify-between px-4 py-1.5 bg-muted border-b border-border">
        <span className="text-xs font-black uppercase tracking-widest text-muted-foreground">{language ?? 'code'}</span>
        <div className="flex items-center gap-2">
          {/* WCAG 2.5.8（A4）：點擊區 ≥24px（p-1.5×2 + icon12 = 24） */}
          <button
            onClick={() => onCopy(code)}
            className="p-1.5 hover:text-primary transition-colors text-muted-foreground"
            title={t('chat.message_item.copy_code')}
          >
            <Copy size={12} />
          </button>
          {onApply && <ApplyButton code={code} language={language} onApply={onApply} />}
        </div>
      </div>
      <pre id={preId} className="p-4 overflow-x-auto custom-scrollbar !bg-transparent !m-0 font-mono text-sm font-bold leading-relaxed">
        <code className={cn(className, "!bg-transparent")}>
          {fold.foldable && !expanded ? fold.preview : children}
        </code>
      </pre>
      {fold.foldable && (
        <button
          type="button"
          onClick={toggle}
          aria-expanded={expanded}
          aria-controls={preId}
          className="flex w-full items-center justify-center gap-1 px-4 py-1.5 bg-muted border-t border-border text-xs font-bold text-muted-foreground hover:text-primary transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary"
        >
          {expanded ? <ChevronUp size={12} aria-hidden="true" /> : <ChevronDown size={12} aria-hidden="true" />}
          {expanded ? t('chat.message_item.code_collapse') : t('chat.message_item.code_expand', { count: fold.lineCount })}
        </button>
      )}
    </div>
  );
}

// 套用按鈕自己管狀態（從 MessageItem 搬來）
function ApplyButton({ code, language, onApply }: { code: string, language?: string, onApply: (c: string, l?: string) => Promise<boolean> }) {
  const { t } = useTranslation();
  const [status, setStatus] = React.useState<'idle' | 'loading' | 'success' | 'fail'>('idle');

  const handleClick = async () => {
    setStatus('loading');
    const success = await onApply(code, language);
    if (success) {
      setStatus('success');
      setTimeout(() => setStatus('idle'), 2000);
    } else {
      setStatus('fail');
      setTimeout(() => setStatus('idle'), 2000);
    }
  };

  return (
    <button
      onClick={handleClick}
      disabled={status === 'loading'}
      className="flex items-center gap-1 px-2 py-0.5 rounded bg-primary/10 hover:bg-primary/20 text-primary text-xs font-bold transition-all disabled:opacity-50"
      title={t('chat.message_item.apply_to_project')}
    >
      {status === 'loading' ? <Loader2 size={10} className="animate-spin mr-1" /> : <Play size={10} fill="currentColor" />}
      {status === 'success' ? (
        <span className="text-status-success font-bold text-xs flex items-center gap-1"><Check size={10}/> OK</span>
      ) : status === 'fail' ? (
        <span className="text-status-error font-bold text-xs">FAIL</span>
      ) : "APPLY"}
    </button>
  );
}
