"use client";

import React, { useState, useEffect, useRef } from "react";
import { useTranslation } from "react-i18next";
import { Textarea } from "./textarea";
import { FileCode2, Globe, Command } from "lucide-react";
import { cn } from "@/lib/utils";
import { useProjectFilePaths } from "@/hooks/useProjectFilePaths";
import { pickMention, typingMention } from "@/lib/mentions";

interface MentionInputProps extends React.TextareaHTMLAttributes<HTMLTextAreaElement> {
  /** 這段對話的專案：`@` 列出它的檔案；沒綁就只有 `@codebase`。 */
  projectId?: string;
  /** 專案的檔案帶不了（在使用者的電腦上，ADR-0378）時要說的話；有這句就不去讀清單。 */
  noFiles?: string;
}

const CODEBASE = "codebase";
const MAX_SHOWN_FILES = 10;

export function MentionInput({ value, onChange, onKeyDown, className, projectId, noFiles, ...props }: MentionInputProps) {
  const { t } = useTranslation();
  const [showMentions, setShowMentions] = useState(false);
  const [mentionQuery, setMentionQuery] = useState("");
  const [selectedIndex, setSelectedIndex] = useState(0);
  const projectFiles = useProjectFilePaths(noFiles ? undefined : projectId, showMentions);
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const containerRef = useRef<HTMLDivElement>(null);


  const query = mentionQuery.toLowerCase();
  const items = [
    ...(CODEBASE.includes(query) ? [CODEBASE] : []),
    ...projectFiles.filter(path => path.toLowerCase().includes(query)).slice(0, MAX_SHOWN_FILES),
  ];
  // 沒有可選的就當沒開：Enter 照常送出。輸入框被外面清空或換掉（送出、切換對話）也算關了
  const typing = showMentions && String(value ?? "").includes(`@${mentionQuery}`);
  const menuOpen = typing && items.length > 0;
  const noteOpen = typing && !!noFiles;

  const selectedRowRef = useRef<HTMLDivElement>(null);
  useEffect(() => { selectedRowRef.current?.scrollIntoView?.({ block: "nearest" }); }, [selectedIndex, menuOpen]);

  const handleInputChange = (e: React.ChangeEvent<HTMLTextAreaElement>) => {
    const val = e.target.value;
    if (onChange) onChange(e);

    const selectionStart = e.target.selectionStart;
    const textBeforeCursor = val.slice(0, selectionStart);
    const mention = typingMention(textBeforeCursor);

    if (mention !== null) {
      setShowMentions(true);
      setMentionQuery(mention);
      setSelectedIndex(0);
      
      // 計算彈出視窗位置 (簡化版：僅放在上方)
      // 在實際生產環境中，可能需要精確計算游標座標
    } else {
      setShowMentions(false);
    }
  };

  const insertMention = (path: string) => {
    if (!textareaRef.current) return;
    const val = String(value || "");
    const selectionStart = textareaRef.current.selectionStart;
    const textBeforeCursor = val.slice(0, selectionStart);
    const textAfterCursor = val.slice(selectionStart);
    
    const newTextBefore = pickMention(textBeforeCursor, path);
    const newValue = newTextBefore + textAfterCursor;

    // 模擬 Event 調用 onChange
    const nativeInputValueSetter = Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, "value")?.set;
    nativeInputValueSetter?.call(textareaRef.current, newValue);
    const event = new Event('input', { bubbles: true });
    textareaRef.current.dispatchEvent(event);

    setShowMentions(false);
    textareaRef.current.focus();
  };

  const handleCustomKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (menuOpen) {
      if (e.key === "ArrowDown") {
        e.preventDefault();
        setSelectedIndex(prev => (prev + 1) % items.length);
      } else if (e.key === "ArrowUp") {
        e.preventDefault();
        setSelectedIndex(prev => (prev - 1 + items.length) % items.length);
      } else if (e.key === "Enter" || e.key === "Tab") {
        e.preventDefault();
        if (items[selectedIndex]) insertMention(items[selectedIndex]);
      } else if (e.key === "Escape") {
        setShowMentions(false);
      }
    } else if (noteOpen && e.key === "Escape") {
      setShowMentions(false);
    } else {
      if (onKeyDown) onKeyDown(e);
    }
  };

  return (
    <div className="relative w-full" ref={containerRef}>
      {noFiles && <p role="status" className="sr-only">{noteOpen && noFiles}</p>}
      {(menuOpen || noteOpen) && (
        <div
          onMouseDown={e => e.preventDefault()} // 不讓輸入框失焦，清單才不會先關掉
          className="absolute bottom-full left-0 mb-2 w-full max-w-md bg-popover border border-border rounded-xl shadow-2xl z-[500] overflow-hidden animate-in fade-in slide-in-from-bottom-2 duration-200"
        >
          <div className="p-2 border-b border-border bg-muted flex items-center gap-2">
            <Command size={12} className="text-muted-foreground" />
            <span className="text-xs font-bold text-muted-foreground">{t("ui.mention_input.title")}</span>
          </div>
          <div className="max-h-60 overflow-y-auto p-1 custom-scrollbar">
            {items.map((path, idx) => (
              <div
                key={path}
                ref={idx === selectedIndex ? selectedRowRef : undefined}
                onClick={() => insertMention(path)}
                className={cn(
                  "flex items-center gap-3 px-3 py-2 rounded-lg cursor-pointer transition-colors",
                  idx === selectedIndex ? "bg-primary-button text-white" : "hover:bg-accent text-foreground"
                )}
              >
                <div className={cn("shrink-0", idx === selectedIndex ? "text-white" : "text-muted-foreground")}>
                  {path === CODEBASE ? <Globe size={14} /> : <FileCode2 size={14} />}
                </div>
                <div className="flex flex-col min-w-16 overflow-hidden">
                  <span className="text-xs font-bold truncate">{path === CODEBASE ? "@codebase" : path.split("/").pop()}</span>
                  <span className={cn("text-xs truncate opacity-70", idx === selectedIndex ? "text-white" : "text-muted-foreground")}>
                    {path === CODEBASE ? t("ui.mention_input.codebase_desc") : path}
                  </span>
                </div>
              </div>
            ))}
            {noteOpen && <p aria-hidden className="px-3 py-2 text-xs text-foreground">{noFiles}</p>}
          </div>
        </div>
      )}
      <Textarea
        {...props}
        ref={textareaRef}
        value={value}
        onChange={handleInputChange}
        onKeyDown={handleCustomKeyDown}
        onBlur={() => setShowMentions(false)}
        className={className}
      />
    </div>
  );
}
