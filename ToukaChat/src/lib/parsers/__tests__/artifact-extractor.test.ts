import { describe, it, expect } from "vitest";
import { extractArtifacts } from "../artifact-extractor";

const fence = (lang: string, body: string) => "```" + lang + "\n" + body + "\n```";
const typeOf = (text: string) => extractArtifacts(text)[0]?.type;

describe("extractArtifacts — react vs web routing (ADR-0114)", () => {
  it("routes a tsx component to 'react'", () => {
    expect(typeOf(fence("tsx", "export default function App(){ return <div>hi</div>; }"))).toBe("react");
  });

  it("routes a jsx code block with hooks to 'react'", () => {
    expect(typeOf(fence("jsx", "function App(){ const [n,setN]=useState(0); return <button onClick={()=>setN(n+1)}>{n}</button>; }"))).toBe("react");
  });

  it("routes `import React` + JSX to 'react' even when fenced as js", () => {
    expect(typeOf(fence("js", "import React from 'react';\nexport default () => <div className='x'>y</div>;"))).toBe("react");
  });

  it("routes a full HTML document to 'web' (not react)", () => {
    expect(typeOf(fence("html", "<!DOCTYPE html><html><body><div>hello</div></body></html>"))).toBe("web");
  });

  it("routes a plain HTML fragment (class, not className) to 'web'", () => {
    expect(typeOf(fence("html", "<div class='box'><button onclick='alert(1)'>go</button></div>"))).toBe("web");
  });

  it("keeps SVG as 'web'", () => {
    expect(typeOf(fence("svg", "<svg><circle cx='1' cy='1' r='1'/></svg>"))).toBe("web");
  });

  it("keeps mermaid as 'mermaid'", () => {
    expect(typeOf(fence("mermaid", "graph TD; A-->B;"))).toBe("mermaid");
  });

  it("honors an explicit <touka_artifact type='react'> tag", () => {
    const text = '<touka_artifact title="Demo" type="react">\nexport default () => <div/>;\n</touka_artifact>';
    const arts = extractArtifacts(text);
    expect(arts[0]?.type).toBe("react");
  });

  it("downgrades an unknown explicit tag type to safe 'code' (ADR-0114)", () => {
    const text = '<touka_artifact title="x" type="evil-exec">\nhello world\n</touka_artifact>';
    expect(extractArtifacts(text)[0]?.type).toBe("code");
  });

  it("normalizes a miscased explicit tag type (React → react)", () => {
    const text = '<touka_artifact title="x" type="React">\nexport default () => <div/>;\n</touka_artifact>';
    expect(extractArtifacts(text)[0]?.type).toBe("react");
  });

  it("downgrades explicit type='react' wrapping a full HTML document to 'web'", () => {
    const text = '<touka_artifact title="x" type="react">\n<!DOCTYPE html><html><body>hi</body></html>\n</touka_artifact>';
    expect(extractArtifacts(text)[0]?.type).toBe("web");
  });
});

// 網頁成品的名稱先用它自己的 <title>，沒有才從上面的文字找（Owner 試用 ADR-0339 時的回饋）
describe("extractArtifacts — web artifact titles", () => {
  const titleOf = (text: string) => extractArtifacts(text)[0]?.title;
  const page = (head: string) => fence("html", `<!DOCTYPE html><html><head>${head}</head><body>x</body></html>`);

  it("uses the page's own <title> before the text above", () => {
    expect(titleOf("**示範**\n" + page("<title>故意出錯的網頁</title>"))).toBe("故意出錯的網頁");
  });

  it("collapses whitespace, decodes common entities and accepts attributes", () => {
    expect(titleOf(page('<TITLE lang="zh">\n  A &amp;\n    B &lt;3&gt;\n</TITLE>'))).toBe("A & B <3>");
  });

  it.each([
    ["no <title>", page("<meta charset='utf-8'>")],
    ["an empty <title>", page("<title>  </title>")],
    ["a <title> still being written", fence("html", "<html><head><title>故意出")],
    ["a <title> tag still being written after a stray </title>", fence("html", '前言</title><title lang="zh')],
  ])("falls back to the text above for %s", (_name, block) => {
    expect(titleOf("**示範**\n" + block)).toBe("示範");
    expect(titleOf(block)).toBe("UI 組件預覽");
  });

  it("leaves React components alone", () => {
    expect(titleOf(fence("tsx", "export default () => <><title>Tab</title><div className='x'/></>;"))).toBe("UI 組件預覽");
  });

  it("ignores a <title> inside an embedded or standalone SVG", () => {
    const card = fence("html", "<div class='card'><svg viewBox='0 0 1 1'><title>關閉</title></svg>hi</div>");
    expect(titleOf("**登入卡片**\n" + card)).toBe("登入卡片");
    expect(titleOf("**圖示**\n" + fence("svg", "<svg><title>關閉</title></svg>"))).toBe("圖示");
    expect(titleOf(page("<title>頁面</title>").replace("<body>x", "<body><svg><title>關閉</title></svg>"))).toBe("頁面");
    const favicon = `<link rel="icon" href="data:image/svg+xml,<svg xmlns='x'><text>T</text></svg>">`;
    expect(titleOf(page(favicon + "<title>頁面</title>"))).toBe("頁面"); // 前面的 SVG 已經關上
  });

  it("does not take other tags that start with title", () => {
    expect(titleOf("**示範**\n" + page("<title-bar>Bar</title-bar>"))).toBe("示範");
    expect(titleOf(page("<title-bar>Bar</title-bar><title>頁面</title>"))).toBe("頁面");
  });

  it("decodes each entity once, including numeric ones, and keeps unknown ones", () => {
    expect(titleOf(page("<title>&quot;A&#39;s&quot; &amp;lt; &middot;&nbsp;&#8212;&#x4E2D;&#0;&apos;</title>")))
      .toBe("\"A's\" &lt; &middot; —中&#0;'");
    // 超出範圍（會讓 fromCodePoint 丟例外）、代理字元、C1 控制字元都原樣留著（用拼的，免得被設計權杖檢查當成色碼）
    const kept = ["x110000", "9999999", "xD800", "150"].map((n) => `&#${n};`).join("");
    expect(titleOf(page(`<title>a${kept}b</title>`))).toBe(`a${kept}b`);
  });

  it("takes the first <title> and still lets an explicit artifact tag win", () => {
    expect(titleOf(page("<title>一</title><title>二</title>"))).toBe("一");
    const tagged = '<touka_artifact title="明寫" type="web">\n<html><head><title>頁面</title></head></html>\n</touka_artifact>';
    expect(titleOf(tagged)).toBe("明寫");
  });
});
