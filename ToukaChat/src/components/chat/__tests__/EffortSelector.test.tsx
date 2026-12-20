import { render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { rememberEffort } from "@/lib/effort";
import { EffortSelector } from "../EffortSelector";

const server = vi.hoisted(() => ({ levels: [] as string[], asked: [] as string[] }));

vi.mock("@/lib/connections", () => ({
  getActiveProxyUrl: () => "http://x",
  fetchTouka: async (_base: string, url: string) => {
    server.asked.push(url);
    return { ok: true, json: async () => ({ levels: server.levels }) };
  },
}));

beforeEach(() => {
  window.localStorage.clear();
  server.levels = ["low", "high"];
  server.asked.length = 0;
});

describe("EffortSelector", () => {
  it("模型不收就不顯示", async () => {
    server.levels = [];
    const { container } = render(<EffortSelector sessionId="s" model="gemini 4" />);
    await waitFor(() => expect(server.asked).toEqual(["/v1/ui/effort-levels?model=gemini%204"]));
    expect(container.textContent).toBe("");
  });

  it("顯示這段對話選過的；這個模型沒有那一級就顯示預設", async () => {
    rememberEffort("s", "high");
    rememberEffort("t", "max");
    render(<><EffortSelector sessionId="s" model="m" /><EffortSelector sessionId="t" model="m" /></>);
    const [first, second] = await screen.findAllByRole("combobox");
    expect(first.textContent).toBe("思考：高");
    expect(second.textContent).toBe("思考：預設");
  });
});
