import { describe, it, expect, vi, beforeEach } from "vitest";
import { act, render, screen, waitFor } from "@testing-library/react";
import ArtifactView from "../ArtifactView";
import { useArtifacts } from "@/hooks/useArtifacts";
import { clearRenderChecks, renderChecksBefore } from "@/lib/artifacts/renderCheckResults";
import type { TreeHistory } from "@/lib/tree_history";
import { useAvatarStatus } from "@/hooks/useAvatarSync";
import { AVATAR_ARTIFACT_ID, avatarNodeId } from "@/lib/avatar/avatarFrame";

// lazy 依賴以 mock 取代（不需真的 Babel/真的 runtime bundle）。
vi.mock("@/lib/artifacts/transpile", () => ({
  transpileArtifact: vi.fn(async (src: string) =>
    src.includes("BREAK")
      ? { error: "Unexpected token (1:0)" }
      : { code: "module.exports.default = function(){ return null; };" },
  ),
}));
vi.mock("@/generated/artifactRuntime", () => ({
  ARTIFACT_RUNTIME: "/*RUNTIME*/window.React={};window.__touka_mount=function(){};",
}));

function setReactArtifact(content: string) {
  useArtifacts.setState({
    artifacts: [{ id: "a1", title: "Demo", type: "react", content }],
    currentArtifactId: "a1",
    isOpen: true,
    activeTab: "artifacts",
  });
}

const frameSrcdoc = () => waitFor(() => {
  const f = document.querySelector('iframe[title="React Artifact"]') as HTMLIFrameElement | null;
  expect(f).not.toBeNull();
  return (f as HTMLIFrameElement).getAttribute("srcdoc") ?? "";
});

describe("ArtifactView — 形象框是面板明確說的（ADR-0351 PR 4）", () => {
  beforeEach(() => {
    useArtifacts.setState({ artifacts: [], avatar: null, currentArtifactId: null });
    useAvatarStatus.setState({ agentId: "Touka", loadView: () => ({ scale: 2, x: 3, y: 4 }) });
  });

  it("選著形象欄位：是形象框，建框時讀記住的檢視", async () => {
    useArtifacts.setState({
      avatar: { id: AVATAR_ARTIFACT_ID, title: "形象", type: "react", content: "export default () => <i/>;", nodeId: avatarNodeId("v1", 1), sessionId: "home" },
      currentArtifactId: AVATAR_ARTIFACT_ID, isOpen: true, activeTab: "artifacts",
    });
    render(<ArtifactView />);
    const srcdoc = await frameSrcdoc();
    expect(srcdoc).toContain("window.toukaView");
    expect(srcdoc).toContain('{"scale":2,"x":3,"y":4}');
  });

  it("回覆的成品就算節點名稱像形象，也不是形象框（拿不到圖、不能存檢視）", async () => {
    useArtifacts.setState({
      artifacts: [{ id: "a1", title: "Demo", type: "react", content: "export default () => <i/>;", nodeId: "touka-avatar:x" }],
      currentArtifactId: "a1", isOpen: true, activeTab: "artifacts",
    });
    render(<ArtifactView />);
    expect(await frameSrcdoc()).not.toContain("toukaView");
  });
});

describe("ArtifactView — React artifact (ADR-0114)", () => {
  beforeEach(() => useArtifacts.setState({ artifacts: [], currentArtifactId: null }));

  it("renders an interactive React artifact in a sandboxed iframe (no same-origin, no network)", async () => {
    setReactArtifact("export default () => <div/>;");
    render(<ArtifactView />);

    const iframe = await waitFor(() => {
      const f = document.querySelector('iframe[title="React Artifact"]') as HTMLIFrameElement | null;
      expect(f).not.toBeNull();
      return f as HTMLIFrameElement;
    });

    // 安全不變式 #2：sandbox 只有 allow-scripts，絕無 same-origin。
    expect(iframe.getAttribute("sandbox")).toBe("allow-scripts");
    const srcdoc = iframe.getAttribute("srcdoc") ?? "";
    expect(srcdoc).toContain("/*RUNTIME*/"); // runtime 已注入
    expect(srcdoc).toContain("__touka_mount"); // 掛載呼叫
    expect(srcdoc).toContain("module.exports.default"); // 轉譯後使用者碼
    expect(srcdoc).toContain("connect-src 'none'"); // 安全不變式 #3：無網路
  });

  it("內容變了時，舊框的結果不記到新內容名下（ADR-0339）", async () => {
    clearRenderChecks();
    const tree = {
      messages: {
        n1: { id: "n1", parentId: null, role: "assistant", content: "", childrenIds: ["u2"], timestamp: 1 },
        u2: { id: "u2", parentId: "n1", role: "user", content: "", childrenIds: [], timestamp: 2 },
      },
      currentId: "u2",
    } as TreeHistory;
    const show = (content: string) => useArtifacts.setState({
      artifacts: [{ id: "a1", nodeId: "n1", title: "Demo", type: "react", content }],
      currentArtifactId: "a1", isOpen: true, activeTab: "artifacts",
    });
    const recorded = () => renderChecksBefore(tree, "u2", { group: false, incognito: false })?.items ?? [];
    show("export default () => <div/>; // v1");
    render(<ArtifactView />);
    // jsdom 會執行框裡的回報程式：等它回報、記下 v1 的結果
    await waitFor(() => expect(recorded()).toHaveLength(1), { timeout: 3000 });
    act(() => show("export default () => <span/>; // v2"));
    expect(recorded()).toHaveLength(1); // v2 還沒轉譯、還沒有自己的框
  });

  it("shows a friendly transpile error instead of crashing", async () => {
    setReactArtifact("BREAK export default");
    render(<ArtifactView />);
    await waitFor(() => {
      expect(screen.getByText(/編譯失敗|Compile failed/)).toBeTruthy();
    });
    // 轉譯失敗時不渲染 iframe
    expect(document.querySelector('iframe[title="React Artifact"]')).toBeNull();
  });
});
