import { useState } from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { MentionInput } from "../MentionInput";

const asked = vi.hoisted(() => [] as string[]);

vi.mock("@/lib/connections", () => ({
  getActiveProxyUrl: () => "http://x",
  fetchTouka: async (_base: string, url: string) => {
    asked.push(url);
    const tree = [
      { path: "src", type: "directory", children: [{ path: "src/main.ts", type: "file" }] },
      { path: "my notes.md", type: "file" },
      { path: "notes\u200b.md", type: "file" }, // 名稱有看不見的字：不列
    ];
    return { ok: true, json: async () => ({ tree }) };
  },
}));

function Box({ projectId, noFiles, onKeyDown }: { projectId?: string; noFiles?: string; onKeyDown?: (key: string) => void }) {
  const [value, setValue] = useState("");
  return (
    <>
      <MentionInput value={value} onChange={e => setValue(e.target.value)} projectId={projectId} noFiles={noFiles} onKeyDown={e => onKeyDown?.(e.key)} />
      <button onClick={() => setValue("")}>clear</button>
    </>
  );
}

function type(text: string): HTMLTextAreaElement {
  const box = screen.getByRole<HTMLTextAreaElement>("textbox");
  fireEvent.change(box, { target: { value: text, selectionStart: text.length } });
  return box;
}

beforeEach(() => { asked.length = 0; });

describe("MentionInput", () => {
  it("打 @ 才去讀專案的檔案，選了放進輸入框", async () => {
    render(<Box projectId="p1" />);
    expect(asked).toEqual([]);
    const box = type("看 @main");
    fireEvent.click(await screen.findByText("src/main.ts"));
    expect(asked).toEqual(["/v1/ui/projects/p1/files"]);
    await waitFor(() => expect(box.value).toBe("看 @src/main.ts "));
  });

  it("名稱有空白的檔加引號", async () => {
    render(<Box projectId="p1" />);
    const box = type("@notes");
    const listed = await screen.findAllByText(/notes.*md$/);
    expect(listed.map(one => one.textContent)).toEqual(["my notes.md", "my notes.md"]); // 名稱與路徑各一次
    fireEvent.click(listed[0]);
    await waitFor(() => expect(box.value).toBe('@"my notes.md" '));
  });

  it("輸入框被清空（送出）或失焦，清單就收起來", async () => {
    render(<Box projectId="p1" />);
    type("@main");
    await screen.findByText("src/main.ts");
    fireEvent.click(screen.getByText("clear"));
    expect(screen.queryByText("src/main.ts")).toBeNull();
    const box = type("@main");
    await screen.findByText("src/main.ts");
    fireEvent.blur(box);
    expect(screen.queryByText("src/main.ts")).toBeNull();
  });

  it("沒綁專案只有 @codebase", () => {
    render(<Box />);
    type("@");
    expect(screen.getByText("@codebase")).toBeTruthy();
    expect(asked).toEqual([]);
  });

  it("專案在電腦上：說 @ 帶不了，不去讀；Enter 照樣送得出去，Esc 先收起說明", () => {
    const onKeyDown = vi.fn();
    const note = () => screen.queryByText("帶不了", { selector: "[aria-hidden]" });
    render(<Box projectId="p1" noFiles="帶不了" onKeyDown={onKeyDown} />);
    const heard = screen.getByRole("status"); // 一直都在，讀螢幕的人才聽得到
    expect(heard.textContent).toBe("");
    expect(note()).toBeNull();
    const box = type("看 @main");
    expect(note()).toBeTruthy();
    expect(heard.textContent).toBe("帶不了");
    fireEvent.keyDown(box, { key: "Enter" });
    expect(onKeyDown.mock.calls).toEqual([["Enter"]]);
    fireEvent.keyDown(box, { key: "Escape" });
    expect(note()).toBeNull();
    fireEvent.keyDown(box, { key: "Escape" });
    expect(onKeyDown.mock.calls).toEqual([["Enter"], ["Escape"]]);
    type("看 @");
    expect(note()).toBeTruthy();
    expect(screen.getByText("@codebase")).toBeTruthy(); // 這一個還是能用
    fireEvent.click(screen.getByText("clear")); // 送出之後清空
    expect(note()).toBeNull();
    expect(heard.textContent).toBe("");
    type("看 @a.md 然後");
    expect(note()).toBeNull();
    expect(asked).toEqual([]);
  });

  it("沒有符合的項目時，按鍵照常交給輸入框（Enter 送得出去）", async () => {
    const onKeyDown = vi.fn();
    render(<Box projectId="p1" onKeyDown={onKeyDown} />);
    const box = type("@小明");
    await waitFor(() => expect(asked).toHaveLength(1));
    fireEvent.keyDown(box, { key: "Enter" });
    fireEvent.keyDown(box, { key: "Escape" });
    expect(onKeyDown.mock.calls).toEqual([["Enter"], ["Escape"]]);
    expect(screen.queryByRole("status")).toBeNull(); // 帶得了檔案的專案沒有那句說明
  });
});
