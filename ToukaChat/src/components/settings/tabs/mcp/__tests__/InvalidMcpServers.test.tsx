import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import React from "react";

const confirmToast = vi.fn();
vi.mock("@/hooks/useConfirmToast", () => ({ useConfirmToast: () => ({ confirmToast }) }));
vi.mock("../McpServerForm", () => ({ McpServerForm: () => null }));
vi.mock("../McpIsolationSection", () => ({ McpIsolationSection: () => null }));
vi.mock("@/lib/connections", () => ({ fetchTouka: vi.fn(), getActiveProxyUrl: () => "http://x" }));

import { MyServersView } from "../MyServersView";

const good = { command: "node", args: ["a.js"], enabled: true };
const props = {
  mcpServers: [], mcpConfig: { good }, restartingKeys: new Set<string>(), isSystemRefreshing: false,
  editingMcpKey: null, saveMcpConfig: vi.fn(), restartMcpServer: vi.fn(), onRefreshList: vi.fn(),
  setEditingMcpKey: vi.fn(), fetchServerTools: vi.fn(), fetchServerResources: vi.fn(),
  fetchServerResourceTemplates: vi.fn(), readServerResource: vi.fn(), fetchServerPrompts: vi.fn(),
  getServerPrompt: vi.fn(),
};

describe("設定頁看不懂的 MCP 伺服器（ADR-0361）", () => {
  beforeEach(() => vi.clearAllMocks());

  it("列出名字、位置與錯誤類型；其他台照常顯示", () => {
    render(<MyServersView {...props} invalidServers={[
      { name: "broken", where: "env.PORT", kind: "string_type" },
      { name: "odd", where: "", kind: "value_error" },
    ]} />);

    const section = screen.getByRole("region", { name: "設定頁看不懂的伺服器" });
    expect(section).toHaveTextContent("broken");
    expect(section).toHaveTextContent("env.PORT");
    expect(section).toHaveTextContent("整個條目");
    expect(screen.getAllByText("good").length).toBeGreaterThan(0);
  });

  it("按刪除要先確認，只點名那一台", () => {
    render(<MyServersView {...props} invalidServers={[{ name: "broken", where: "type", kind: "extra_forbidden" }]} />);

    fireEvent.click(screen.getByRole("button", { name: "刪除「broken」" }));
    expect(props.saveMcpConfig).not.toHaveBeenCalled();
    confirmToast.mock.calls[0][1]();

    expect(props.saveMcpConfig).toHaveBeenCalledWith({ good }, ["broken"]);
  });

  it("沒有看不懂的就不出現", () => {
    render(<MyServersView {...props} />);
    expect(screen.queryByRole("region", { name: "設定頁看不懂的伺服器" })).toBeNull();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("整份讀不出來：說明原因，可以重讀", () => {
    const onReload = vi.fn();
    render(<MyServersView {...props} mcpConfig={{}} loadProblem="「server_config.json」的內容讀不懂" onReload={onReload} />);

    expect(screen.getByRole("alert")).toHaveTextContent("server_config.json");
    expect(screen.queryByText("尚未匯入或安裝任何 MCP")).toBeNull(); // 不能讓人以為設定不見了
    fireEvent.click(screen.getByRole("button", { name: "重新讀取" }));
    expect(onReload).toHaveBeenCalledTimes(1);
  });
});
