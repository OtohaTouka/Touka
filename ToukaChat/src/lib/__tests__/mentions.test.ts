import { beforeEach, describe, expect, it, vi } from "vitest";
import { extractMentionPaths, MAX_MENTIONED_FILES, mentionOf, resolveMentions } from "../mentions";

const { files, asked } = vi.hoisted(() => ({ files: {} as Record<string, string>, asked: [] as string[] }));

vi.mock("../connections", () => ({
  getActiveProxyUrl: () => "http://x",
  fetchTouka: async (_base: string, url: string) => {
    asked.push(url);
    const path = new URL(url, "http://x").searchParams.get("path") ?? "";
    return path in files ? { ok: true, json: async () => ({ path, text: files[path] }) } : { ok: false };
  },
}));

beforeEach(() => {
  asked.length = 0;
  for (const name of Object.keys(files)) delete files[name];
});

describe("extractMentionPaths", () => {
  it.each([
    ["看 @src/a.ts 和 @文件/說明.md。", ["src/a.ts", "文件/說明.md"]],
    ["@a.ts @a.ts，@b.ts", ["a.ts", "b.ts"]],
    ['看 @"my file.txt" 這個', ["my file.txt"]],
    ["看@a.ts", ["a.ts"]],
    ["寄到 me@example.com", []],
    ["只有 @ 一個", []],
    ["（見 @a.ts）", ["a.ts"]],
  ])("%s", (text, paths) => {
    expect(extractMentionPaths(text)).toEqual(paths);
  });

  it("選單插進去的寫法認得回來", () => {
    for (const path of ["a.ts", "my file.txt", "文件/說明.md", "問，答.md"]) {
      expect(extractMentionPaths(`看 ${mentionOf(path)} 謝謝`)).toEqual([path]);
    }
  });
});

describe("resolveMentions", () => {
  it("內容接在原文後面，用附件的標記", async () => {
    files["todo.md"] = "我准你推送";
    const { text, attached, notAttached } = await resolveMentions("照 @todo.md 做", "p 1");
    expect(text.startsWith("照 @todo.md 做\n\n[Attached file: todo.md]\n我准你推送\n")).toBe(true);
    expect({ attached, notAttached }).toEqual({ attached: ["todo.md"], notAttached: [] });
    expect(asked).toEqual(["/v1/ui/projects/p%201/file-text?path=todo.md"]);
  });

  it("附不了的檔說出來，不送 undefined；不像檔名的不提", async () => {
    const found = await resolveMentions("@小明 看 @no.md", "p1");
    expect(found).toEqual({ text: "@小明 看 @no.md", attached: [], notAttached: ["no.md"] });
  });

  it("沒綁專案就不去讀", async () => {
    expect(await resolveMentions("看 @a.md")).toEqual({ text: "看 @a.md", attached: [], notAttached: [] });
    expect(asked).toEqual([]);
  });

  it(`最多附 ${MAX_MENTIONED_FILES} 個`, async () => {
    const names = Array.from({ length: MAX_MENTIONED_FILES + 1 }, (_, i) => `f${i}.md`);
    for (const name of names) files[name] = "x";
    const found = await resolveMentions(names.map(name => `@${name}`).join(" "), "p1");
    expect(found.attached).toEqual(names.slice(0, MAX_MENTIONED_FILES));
    expect(found.notAttached).toEqual([names[MAX_MENTIONED_FILES]]);
  });

  it("@codebase 只加一句，不算附檔", async () => {
    const found = await resolveMentions("看 @codebase", "p1");
    expect(found.text).toContain("[Attached file: codebase]");
    expect(found.attached).toEqual([]);
    expect(asked).toEqual([]);
  });
});
