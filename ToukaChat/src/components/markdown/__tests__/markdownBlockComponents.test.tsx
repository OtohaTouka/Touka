import { describe, it, expect, vi } from "vitest";
import { render } from "@testing-library/react";
import React from "react";
import { SafeMarkdown } from "../SafeMarkdown";
import { MARKDOWN_BLOCK_COMPONENTS } from "../markdownBlockComponents";

vi.mock("@/lib/connections", () => ({ getActiveProxyUrl: () => "http://localhost:8000" }));

// 專案沒有裝 typography 外掛，`prose` 沒有作用：回覆裡的清單、標題、引用要自己給樣式（Owner 11/30「行距很大」）
const show = (markdown: string) =>
  render(<SafeMarkdown components={MARKDOWN_BLOCK_COMPONENTS}>{markdown}</SafeMarkdown>).container;

describe("MARKDOWN_BLOCK_COMPONENTS", () => {
  it("keeps the line breaks written inside a paragraph", () => {
    const p = show("第一行\n第二行\n\n下一段").querySelector("p")!;
    expect(p).toHaveClass("whitespace-pre-wrap");
    expect(p.textContent).toBe("第一行\n第二行");
  });

  it("gives lists their markers and keeps the start number", () => {
    const box = show("- a\n- b\n\n3. c\n4. d");
    expect(box.querySelector("ul")).toHaveClass("list-disc", "pl-6");
    const ol = box.querySelector("ol")!;
    expect(ol).toHaveClass("list-decimal", "pl-6");
    expect(ol.getAttribute("start")).toBe("3");
  });

  it("puts no bullet in front of a checkbox but keeps it on plain items in the same list", () => {
    const ul = show("- [x] done\n- plain").querySelector("ul")!;
    expect(ul.querySelectorAll("input[type=checkbox]")).toHaveLength(1);
    const [task, plain] = ul.querySelectorAll("li");
    expect(task).toHaveClass("task-list-item", "list-none");
    expect(plain).not.toHaveClass("list-none");
    expect(ul).toHaveClass("list-disc");
  });

  // 審查員實測：緊湊清單的文字直接放在 li 裡；li 要保留換行，但夾在區塊之間的換行字元不能變成空白行
  it("keeps the line breaks written inside a tight list item", () => {
    const li = show("- 第一行\n  第二行\n- 下一項").querySelector("li")!;
    expect(li).toHaveClass("whitespace-pre-wrap");
    expect(li.textContent).toBe("第一行\n第二行");
  });

  const blankTextNodes = (el: Element) =>
    [...el.childNodes].filter((n) => n.nodeType === Node.TEXT_NODE && /^\s*$/.test(n.textContent ?? ""));

  it("leaves no blank text between the blocks of a list item, a nested list or a quote", () => {
    const box = show("- a\n  - b\n  - c\n\n> q1\n>\n> - d\n\n- e\n\n  f\n\n- g");
    for (const el of box.querySelectorAll("li, ul, ol, blockquote")) {
      expect(blankTextNodes(el)).toEqual([]);
    }
  });

  // 項目裡的區塊後面接文字（技術回答常見的步驟清單）：區塊前後都不能多一行空白；
  // 鬆散項目最後是引用或表格時，結尾那個換行字元也要拿掉
  it.each([
    ["a code block", "1. 執行指令：\n   ```bash\n   npm install\n   ```\n   然後重新啟動。\n2. 下一步"],
    ["a heading", "- a\n  ## 小標\n  b"],
    ["a rule", "- a\n  ***\n  b"],
    ["a quote", "- a\n  > q\n\n  b"],
    ["a table", "- a\n\n  | x |\n  |---|\n  | 1 |\n\n  b"],
    ["a quote at the end", "- a\n\n  > q"],
    ["a table at the end", "- a\n\n  | x |\n  |---|\n  | 1 |"],
  ])("leaves no blank line around %s inside a list item", (_name, markdown) => {
    const li = show(markdown).querySelector("li")!;
    expect(li.children.length).toBeGreaterThan(0);
    expect(blankTextNodes(li)).toEqual([]);
  });

  it("keeps a non-breaking space and spaces between words next to a block", () => {
    const { li: ListItem } = MARKDOWN_BLOCK_COMPONENTS;
    const nbsp = String.fromCharCode(0xa0);
    const li = render(<ListItem>{["a", nbsp, <ul key="u" />]}</ListItem>).container.querySelector("li")!;
    expect(li.textContent).toBe("a" + nbsp);
    expect(show("- **a** *b*\n  - c").querySelector("li")!.textContent).toBe("a bc");
  });

  it("spaces loose list items wider than the paragraphs inside them", () => {
    const box = show("- a\n\n  b\n- c\n\n---\n\n- x\n- y");
    const [loose, tight] = box.querySelectorAll("ul");
    expect(loose).toHaveClass("space-y-3");
    expect(loose.querySelector("li")).toHaveClass("space-y-2");
    expect(tight).toHaveClass("space-y-1");
    expect(tight.querySelector("li")).not.toHaveClass("space-y-2");
  });

  it("does not add a second line break after a hard break", () => {
    expect(show("a  \nb").querySelector("p")!.innerHTML).toBe("a<br>b");
    expect(show("- a\\\n  b").querySelector("li")!.innerHTML).toBe("a<br>b");
  });

  // 線條用字色加透明度：使用者泡泡是彩色底白字，主題的淡框線在上面幾乎看不見
  it("gives tables borders and cell padding", () => {
    const box = show("| a | b |\n|---|---|\n| 1 | 2 |");
    for (const cell of box.querySelectorAll("th, td")) {
      expect(cell).toHaveClass("border", "border-current/30", "px-2", "py-1");
    }
  });

  it.each(["h1", "h2", "h3", "h4", "h5", "h6"])("makes %s bold", (tag) => {
    const level = Number(tag.slice(1));
    expect(show(`${"#".repeat(level)} 標題`).querySelector(tag)).toHaveClass("font-bold");
  });

  it("marks quotes and rules with a line in the text colour and keeps the quote text as is", () => {
    const box = show("> 引用\n\n---");
    const quote = box.querySelector("blockquote")!;
    expect(quote).toHaveClass("border-l-2", "border-current/30", "pl-3");
    // 使用者泡泡是彩色底白字，灰字或降透明度都會低於可讀的對比（審查員實測）
    expect(quote).not.toHaveClass("text-muted-foreground");
    expect(quote).not.toHaveClass("opacity-80");
    expect(box.querySelector("hr")).toHaveClass("border-current/30");
  });

  it("does not leak the markdown node into the page", () => {
    const box = show("段落\n\n- a\n\n> b\n\n| a |\n|---|\n| 1 |");
    for (const el of box.querySelectorAll("p, ul, li, blockquote, table, th, td")) {
      expect(el.hasAttribute("node")).toBe(false);
    }
  });
});
