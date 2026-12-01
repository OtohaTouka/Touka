import React from "react";
import { cn } from "@/lib/utils";

/**
 * 回覆的 Markdown 區塊樣式（第 19 項 A1；Owner 11/30「回答中間行距很大」）。
 *
 * 專案沒有裝 typography 外掛，`prose` 沒有作用，清單沒有符號、標題和內文一樣。以前回覆框整個
 * `whitespace-pre-wrap`，Markdown 夾在區塊之間的換行字元就成了唯一的間隔，清單前後還會空兩行。
 * 現在區塊之間的距離由回覆框的 `space-y-*` 給；段落自己 `whitespace-pre-wrap`，段落裡換的行照舊保留。
 */
type BlockProps<T extends keyof React.JSX.IntrinsicElements> = React.ComponentPropsWithoutRef<T> & { node?: unknown };

const TASK_LIST_CLASS = "contains-task-list";

function Paragraph({ node: _node, className, ...rest }: BlockProps<"p">) {
  return <p {...rest} className={cn("whitespace-pre-wrap", className)} />;
}

function UnorderedList({ node: _node, className, ...rest }: BlockProps<"ul">) {
  const marker = className?.split(" ").includes(TASK_LIST_CLASS) ? "list-none" : "list-disc";
  return <ul {...rest} className={cn(marker, "pl-6 space-y-1", className)} />;
}

function OrderedList({ node: _node, className, ...rest }: BlockProps<"ol">) {
  return <ol {...rest} className={cn("list-decimal pl-6 space-y-1", className)} />;
}

function ListItem({ node: _node, className, ...rest }: BlockProps<"li">) {
  return <li {...rest} className={cn("space-y-2", className)} />;
}

function Quote({ node: _node, className, ...rest }: BlockProps<"blockquote">) {
  return <blockquote {...rest} className={cn("border-l-2 border-border pl-3 text-muted-foreground space-y-2", className)} />;
}

function Rule({ node: _node, className, ...rest }: BlockProps<"hr">) {
  return <hr {...rest} className={cn("border-border", className)} />;
}

const HEADING_CLASS = "font-bold";
function H1({ node: _node, className, ...rest }: BlockProps<"h1">) { return <h1 {...rest} className={cn(HEADING_CLASS, className)} />; }
function H2({ node: _node, className, ...rest }: BlockProps<"h2">) { return <h2 {...rest} className={cn(HEADING_CLASS, className)} />; }
function H3({ node: _node, className, ...rest }: BlockProps<"h3">) { return <h3 {...rest} className={cn(HEADING_CLASS, className)} />; }
function H4({ node: _node, className, ...rest }: BlockProps<"h4">) { return <h4 {...rest} className={cn(HEADING_CLASS, className)} />; }
function H5({ node: _node, className, ...rest }: BlockProps<"h5">) { return <h5 {...rest} className={cn(HEADING_CLASS, className)} />; }
function H6({ node: _node, className, ...rest }: BlockProps<"h6">) { return <h6 {...rest} className={cn(HEADING_CLASS, className)} />; }

/** 給 `SafeMarkdown` 的 `components`；呼叫端自己的元件放在後面就能蓋過。 */
export const MARKDOWN_BLOCK_COMPONENTS = {
  p: Paragraph,
  ul: UnorderedList,
  ol: OrderedList,
  li: ListItem,
  blockquote: Quote,
  hr: Rule,
  h1: H1,
  h2: H2,
  h3: H3,
  h4: H4,
  h5: H5,
  h6: H6,
};
