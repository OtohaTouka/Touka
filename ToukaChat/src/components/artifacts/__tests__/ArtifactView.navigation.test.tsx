/**
 * artifact-feedback PR 1：成品區下方的「較舊／較新」和編號同一個方向（舊的在前，1～N 由舊到新），
 * 按鈕文字走翻譯。
 */
import { describe, it, expect, beforeEach } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import ArtifactView from "../ArtifactView";
import { useArtifacts } from "@/hooks/useArtifacts";

const three = [
  { id: "x1", title: "一", type: "markdown" as const, content: "# 一", nodeId: "a1" },
  { id: "x2", title: "二", type: "markdown" as const, content: "# 二", nodeId: "a2" },
  { id: "x3", title: "三", type: "markdown" as const, content: "# 三", nodeId: "a3" },
];

function show(currentArtifactId: string) {
  useArtifacts.setState({ artifacts: three, currentArtifactId, isOpen: true, activeTab: "artifacts" });
  render(<ArtifactView />);
}

describe("ArtifactView — 下方的較舊／較新", () => {
  beforeEach(() => useArtifacts.setState({ artifacts: [], currentArtifactId: null }));

  it("看最新的時是「3 / 3」：較舊可按、較新灰掉", () => {
    show("x3");
    expect(screen.getByText("3 / 3")).toBeTruthy();
    expect(screen.getByRole("button", { name: /較舊/ })).not.toBeDisabled();
    expect(screen.getByRole("button", { name: /較新/ })).toBeDisabled();
  });

  it("按較舊到「2 / 3」，再按較新回到「3 / 3」", () => {
    show("x3");
    fireEvent.click(screen.getByRole("button", { name: /較舊/ }));
    expect(screen.getByText("2 / 3")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /較新/ }));
    expect(screen.getByText("3 / 3")).toBeTruthy();
  });

  it("看最舊的時是「1 / 3」：較舊灰掉", () => {
    show("x1");
    expect(screen.getByText("1 / 3")).toBeTruthy();
    expect(screen.getByRole("button", { name: /較舊/ })).toBeDisabled();
  });

  it("面板上的按鈕不再寫死英文", () => {
    show("x3");
    for (const english of ["Older", "Newer", "PREVIEW", "CODE", "Apply to Project"]) {
      expect(screen.queryByText(new RegExp(english))).toBeNull();
    }
  });
});
