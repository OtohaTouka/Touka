import { describe, it, expect } from "vitest";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";

/**
 * 靜態源碼掃描，鎖死 ADR-0114 的安全不變式（防未來改動悄悄破壞）：
 *   #1 父層轉譯器絕不執行使用者碼（禁 eval / new Function）。
 *   #2 artifact 預覽 iframe 絕不取得 same-origin。
 */
const read = (rel: string) => readFileSync(resolve(__dirname, rel), "utf8");

describe("artifact security invariants (static source scan, ADR-0114)", () => {
  // 比對「實際用法」而非解說性註解：呼叫需帶括號、sandbox 值需在字串字面內。
  it("#1 transpile.ts never executes user code (no eval(...) / new Function(...) call)", () => {
    const src = read("../transpile.ts");
    expect(src).not.toMatch(/\beval\s*\(/);
    expect(src).not.toMatch(/\bnew\s+Function\s*\(/);
  });

  it("#2 sandbox.ts never grants same-origin inside a string value", () => {
    expect(read("../sandbox.ts")).not.toMatch(/["'][^"'\n]*allow-same-origin/);
  });

  it.each([
    "../../../components/artifacts/ArtifactView.tsx",
    "../../../components/artifacts/CheckedFrame.tsx",
  ])("#2 %s never hardcodes allow-same-origin in a sandbox value", (file) => {
    expect(read(file)).not.toMatch(/["'][^"'\n]*allow-same-origin/);
  });

  // ADR-0339：預覽結果的父層程式只讀框送來的訊息，絕不執行成品程式
  it.each([
    "../renderCheck.ts",
    "../renderCheckResults.ts",
    "../../../hooks/useArtifactRenderReport.ts",
    "../../../components/artifacts/CheckedFrame.tsx",
    // ADR-0348：送對話狀態進框的父層程式
    "../emotionTag.ts",
    "../chatSignal.ts",
    "../../../hooks/useChatSignal.ts",
    "../../../hooks/useChatSignalRelay.ts",
    // ADR-0348 修訂 B2：收框的點擊、送固定句子的父層程式
    "../chatTouch.ts",
    "../../../hooks/useChatTouch.ts",
    "../../../hooks/useChatTouchPort.ts",
    "../../../components/artifacts/TouchSwitch.tsx",
    // ADR-0351 PR 4：送圖進形象框、收記住的檢視、讀形象的父層程式
    "../../avatar/avatarFrame.ts",
    "../../avatar/avatarView.ts",
    "../../../hooks/useAvatarFrame.ts",
    "../../../hooks/useAvatarSync.ts",
    "../../../components/artifacts/AvatarBar.tsx",
  ])("#1 %s never executes code (no eval(...) / new Function(...) call)", (file) => {
    const src = read(file);
    expect(src).not.toMatch(/\beval\s*\(/);
    expect(src).not.toMatch(/\bnew\s+Function\s*\(/);
  });

  it("ADR-0339: the frame is the one ARTIFACT_SANDBOX frame, with no extra permissions", () => {
    const src = read("../../../components/artifacts/CheckedFrame.tsx");
    expect(src).toMatch(/sandbox=\{ARTIFACT_SANDBOX\}/);
    expect(src).not.toMatch(/\ballow=/);
  });
});
