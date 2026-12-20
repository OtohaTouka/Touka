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
    ];
    return { ok: true, json: async () => ({ tree }) };
  },
}));

function Box({ projectId, onKeyDown }: { projectId?: string; onKeyDown?: () => void }) {
  const [value, setValue] = useState("");
  return <MentionInput value={value} onChange={e => setValue(e.target.value)} projectId={projectId} onKeyDown={onKeyDown} />;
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
    fireEvent.click((await screen.findAllByText("my notes.md"))[0]);
    await waitFor(() => expect(box.value).toBe('@"my notes.md" '));
  });

  it("沒綁專案只有 @codebase", () => {
    render(<Box />);
    type("@");
    expect(screen.getByText("@codebase")).toBeTruthy();
    expect(asked).toEqual([]);
  });

  it("沒有符合的項目時，按鍵照常交給輸入框（Enter 送得出去）", async () => {
    const onKeyDown = vi.fn();
    render(<Box projectId="p1" onKeyDown={onKeyDown} />);
    const box = type("@小明");
    await waitFor(() => expect(asked).toHaveLength(1));
    fireEvent.keyDown(box, { key: "Enter" });
    expect(onKeyDown).toHaveBeenCalledTimes(1);
  });
});
