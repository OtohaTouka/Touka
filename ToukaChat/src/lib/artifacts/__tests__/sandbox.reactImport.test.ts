/**
 * artifact-feedback PR 1（ADR-0114 修訂）：React 成品寫 `import React from 'react'` 會被轉譯成
 * `require("react")`。框裡的 require 只在名稱完全是 `react` 時交出框裡已載入的 React；
 * 其他名稱（含 `react/jsx-runtime`、`react-dom`）照舊丟「不支援匯入」，React 沒載入就丟「runtime 沒載入」。
 *
 * 只抽出沙箱文件裡那一行 require 的定義來跑（不執行成品程式）；React 真的掛上去由實際驗證證明。
 */
import { describe, it, expect } from "vitest";
import { buildReactSrcDoc } from "../sandbox";

const MSGS = { noComponent: "no component", noImportPrefix: "no import: ", runtimeUnavailable: "no runtime" };

type RequireFn = (name: string) => unknown;

/** 沙箱文件裡 `function require(...){...}` 那一行，在給定的 window 下建出來。 */
function sandboxRequire(fakeWindow: Record<string, unknown>): RequireFn {
  const doc = buildReactSrcDoc({ runtime: "", code: "", scaleMode: "fit", messages: MSGS, nonce: "nonce-1" });
  const line = doc.split("\n").find((l) => l.startsWith("function require("));
  expect(line).toBeDefined();
  // 測試裡只跑沙箱文件自己的 require 定義，看它怎麼對應名稱（不執行成品程式）
  return new Function("window", `${line}\nreturn require;`)(fakeWindow) as RequireFn;
}

describe("React 成品的 require", () => {
  const React = { createElement: () => null, useState: () => [0, () => {}] };

  it("`react` 交出框裡已載入的 React", () => {
    expect(sandboxRequire({ React })("react")).toBe(React);
  });

  it.each(["react-dom", "react-dom/client", "react/jsx-runtime", "reactx", "recharts", "./Button"])(
    "其他名稱照舊丟「不支援匯入」：%s",
    (name) => {
      expect(() => sandboxRequire({ React })(name)).toThrow(`no import: ${name}`);
    },
  );

  it("React 沒載入時丟「runtime 沒載入」，不回 undefined", () => {
    expect(() => sandboxRequire({})("react")).toThrow("no runtime");
  });
});
