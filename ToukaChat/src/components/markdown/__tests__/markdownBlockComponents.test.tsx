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

  it("does not put a bullet in front of a task list checkbox", () => {
    const ul = show("- [x] done\n- [ ] todo").querySelector("ul")!;
    expect(ul).toHaveClass("contains-task-list", "list-none");
    expect(ul).not.toHaveClass("list-disc");
    expect(ul.querySelectorAll("input[type=checkbox]")).toHaveLength(2);
  });

  it("separates the paragraphs inside a loose list item", () => {
    expect(show("- a\n\n  b\n- c").querySelector("li")).toHaveClass("space-y-2");
  });

  it.each(["h1", "h2", "h3", "h4", "h5", "h6"])("makes %s bold", (tag) => {
    const level = Number(tag.slice(1));
    expect(show(`${"#".repeat(level)} 標題`).querySelector(tag)).toHaveClass("font-bold");
  });

  it("marks quotes and rules with the theme border", () => {
    const box = show("> 引用\n\n---");
    expect(box.querySelector("blockquote")).toHaveClass("border-l-2", "border-border", "pl-3");
    expect(box.querySelector("hr")).toHaveClass("border-border");
  });

  it("does not leak the markdown node into the page", () => {
    const box = show("段落\n\n- a\n\n> b");
    for (const el of box.querySelectorAll("p, ul, li, blockquote")) {
      expect(el.hasAttribute("node")).toBe(false);
    }
  });
});
