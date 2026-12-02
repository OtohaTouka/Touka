import React from "react";
import { cn } from "@/lib/utils";

/**
 * 回覆的 Markdown 區塊樣式（第 19 項 A1；Owner 11/30「回答中間行距很大」）。
 *
 * 專案沒有裝 typography 外掛，`prose` 沒有作用，清單沒有符號、標題和內文一樣。以前回覆框整個
 * `whitespace-pre-wrap`，Markdown 夾在區塊之間的換行字元就成了唯一的間隔，清單前後還會空兩行。
 * 現在區塊之間的距離由回覆框與各容器的 `space-y-*` 給；段落與清單項目自己 `whitespace-pre-wrap`，
 * 裡面換的行照舊保留（UX 換行保留規則）。容器裡夾在區塊之間的空白字串拿掉，不然在保留換行的
 * 清單項目裡（巢狀清單、引用都會繼承）又會變成空白行。
 */
type BlockProps<T extends keyof React.JSX.IntrinsicElements> = React.ComponentPropsWithoutRef<T> & { node?: unknown };
type HastLike = { type?: unknown; tagName?: unknown; children?: unknown };

const BLOCK_TAGS: ReadonlySet<string> = new Set([
  "p", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "li", "blockquote", "pre", "hr",
  "table", "thead", "tbody", "tr", "th", "td", "div", "section", "details",
]);
// 只認 ASCII 空白：不換行空白（U+00A0）等是有意放的
const BLANK_RE = /^[ \t\n\r\f]*$/;
const TASK_LIST_ITEM_CLASS = "task-list-item";

const hastChildren = (node: unknown): HastLike[] => {
  const children = (node as HastLike | undefined)?.children;
  return Array.isArray(children) ? (children as HastLike[]) : [];
};

/** 子元素的標籤：自訂元件看 react-markdown 傳的 `node`（passNode），一般元素看 type。 */
function tagOf(child: React.ReactNode): string | undefined {
  if (!React.isValidElement(child)) return undefined;
  if (typeof child.type === "string") return child.type;
  const tag = (child.props as { node?: HastLike }).node?.tagName;
  return typeof tag === "string" ? tag : undefined;
}

const isBlock = (child: React.ReactNode | undefined) => BLOCK_TAGS.has(tagOf(child) ?? "");
const isBlank = (child: React.ReactNode | undefined) => typeof child === "string" && BLANK_RE.test(child);

/**
 * 拿掉緊鄰區塊的空白字串：Markdown 轉換時在區塊前後插的換行字元，不是內容（例如清單項目裡
 * 程式碼區塊後面接文字時，中間那個）。字和行內元素之間的空白、換行照留。
 */
function withoutBlockWhitespace(children: React.ReactNode): React.ReactNode[] {
  const list = React.Children.toArray(children);
  return list.filter((child, i) => !(isBlank(child) && (isBlock(list[i - 1]) || isBlock(list[i + 1]))));
}

/** 硬換行（行尾兩個空白或反斜線）是 `<br>` 後面再跟一個換行字元；保留換行時會換兩次，拿掉那個字元。 */
function withoutBreakNewline(children: React.ReactNode[]): React.ReactNode[] {
  return children.map((child, i) =>
    typeof child === "string" && child.startsWith("\n") && tagOf(children[i - 1]) === "br" ? child.slice(1) : child,
  );
}

/** 鬆散清單（項目裡有段落）：項目之間比項目裡的段落再寬一點。 */
const isLooseList = (node: unknown) =>
  hastChildren(node).some((item) => hastChildren(item).some((child) => child.tagName === "p"));

function Paragraph({ node: _node, className, children, ...rest }: BlockProps<"p">) {
  return (
    <p {...rest} className={cn("whitespace-pre-wrap", className)}>
      {withoutBreakNewline(React.Children.toArray(children))}
    </p>
  );
}

function UnorderedList({ node, className, children, ...rest }: BlockProps<"ul">) {
  return (
    <ul {...rest} className={cn("list-disc pl-6", isLooseList(node) ? "space-y-3" : "space-y-1", className)}>
      {withoutBlockWhitespace(children)}
    </ul>
  );
}

function OrderedList({ node, className, children, ...rest }: BlockProps<"ol">) {
  return (
    <ol {...rest} className={cn("list-decimal pl-6", isLooseList(node) ? "space-y-3" : "space-y-1", className)}>
      {withoutBlockWhitespace(children)}
    </ol>
  );
}

function ListItem({ node: _node, className, children, ...rest }: BlockProps<"li">) {
  const items = withoutBreakNewline(withoutBlockWhitespace(children));
  const task = className?.split(" ").includes(TASK_LIST_ITEM_CLASS);
  return (
    <li {...rest} className={cn("whitespace-pre-wrap", items.some(isBlock) && "space-y-2", task && "list-none", className)}>
      {items}
    </li>
  );
}

// 線條用字色加透明度：使用者泡泡是彩色底白字，主題的淡框線在上面幾乎看不見（審查員實測對比約 1.1:1）
const LINE_CLASS = "border-current/30";

function Quote({ node: _node, className, children, ...rest }: BlockProps<"blockquote">) {
  // 字不變灰、不降透明度：使用者泡泡上會低於可讀的對比；只用左線區分
  return (
    <blockquote {...rest} className={cn("border-l-2 pl-3 space-y-2", LINE_CLASS, className)}>
      {withoutBlockWhitespace(children)}
    </blockquote>
  );
}

function Rule({ node: _node, className, ...rest }: BlockProps<"hr">) {
  return <hr {...rest} className={cn(LINE_CLASS, className)} />;
}

const CELL_CLASS = cn("border px-2 py-1", LINE_CLASS);
function HeaderCell({ node: _node, className, ...rest }: BlockProps<"th">) {
  return <th {...rest} className={cn(CELL_CLASS, "font-bold text-left", className)} />;
}
function DataCell({ node: _node, className, ...rest }: BlockProps<"td">) {
  return <td {...rest} className={cn(CELL_CLASS, className)} />;
}
function Table({ node: _node, className, ...rest }: BlockProps<"table">) {
  return <table {...rest} className={cn("border-collapse", className)} />;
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
  table: Table,
  th: HeaderCell,
  td: DataCell,
  h1: H1,
  h2: H2,
  h3: H3,
  h4: H4,
  h5: H5,
  h6: H6,
};
