/**
 * Artifact 預覽 iframe 的沙箱 SSOT（選項 A，ADR-0114）。
 *
 * CSP 與 sandbox 屬性集中於此，WebRenderer 與 ReactRenderer 共用，避免漂移（安全不變式 #3）。
 * 核心保證：`connect-src 'none'`（不能用 fetch、XHR、WebSocket 連網；WebRTC 擋不住、框自己換頁由網頁的
 * `frame-src 'none'` 擋，見 ADR-0337 2026-12-08 修訂）、無外部 script host（無 CDN）、
 * `sandbox` **永不含 allow-same-origin**（→ 拿不到父視窗 token/cookie，安全不變式 #2）。
 * 沿襲歷次資安加固 P2 / P12 / DA10。
 */

import {
  CHECK_CHANNEL,
  MAX_FRAME_PROBLEM_CHARS,
  MAX_FRAME_PROBLEMS,
  REPORT_DELAY_MS,
} from './renderCheck';
import { CHAT_SIGNAL_CHANNEL, CHAT_SIGNAL_STATES } from './chatSignal';
import { CHAT_EMOTIONS } from './emotionTag';
import { CHAT_TOUCH_CHANNEL } from './chatTouch';
import { AVATAR_ASSETS_CHANNEL, AVATAR_VIEW_CHANNEL } from '@/lib/avatar/avatarFrame';
import type { AvatarView } from '@/lib/avatar/avatarView';

// 預覽 iframe 的 CSP（離線、無外連、僅 inline）。
// ADR-0114 複審：img/font/media-src 不放行 `https:`——否則惡意 artifact 可把資料編碼進
// 遠端 GET（Image().src / @font-face / <video>）外洩，繞過 connect-src 'none'；而 Option A 的
// 互動 React 會放大此風險（可擷取預覽內鍵入內容逐字外送）。收斂為 `data: blob:` 使「完全離線」
// 名副其實——代價：artifact 無法載入遠端圖片（請改用 data: 內嵌）。
export const ARTIFACT_CSP =
  "default-src 'none'; " +
  "script-src 'unsafe-inline'; " +
  "style-src 'unsafe-inline'; " +
  "img-src data: blob:; " +
  "font-src data:; " +
  "media-src data: blob:; " +
  "connect-src 'none'; " +
  "form-action 'none'; " +
  "base-uri 'none';";

/** 預覽 iframe 的 sandbox 屬性。**永不**加 allow-same-origin / allow-forms / allow-downloads。 */
export const ARTIFACT_SANDBOX = "allow-scripts";

/**
 * 轉義注入 `<script>` 的字串，防止內容中的 `</script>` 提前關閉腳本標籤而逸出沙箱。
 * 在 JS 字串中 `<\/script>` 與 `</script>` 等義，但 HTML 解析器不會視之為關閉標籤。
 */
export function escapeForScript(s: string): string {
  return s.replace(/<\/(script)/gi, "<\\/$1");
}

// 預覽 iframe 文件的基礎 CSS。此處硬編色（#333/#fff）為**隔離 iframe 文件**的可讀性 fallback
// ——iframe 是獨立 document、拿不到 app 的 Design Token/CSS 變數，故無法（也不應）走 tokens.ts；
// 與既有 WebRenderer 一致（內聯於含 ${} 的樣板字串內，非 app UI 範疇）。
const SHARED_BODY_STYLE = (scaleMode: "fit" | "original"): string =>
  `*,*::before,*::after{box-sizing:border-box;margin:0;padding:0}
body{background:transparent;padding:20px;font-family:sans-serif;color:#333;margin:0;${
    scaleMode === "fit" ? "overflow:hidden;max-width:100vw;" : ""
  }}
@media (prefers-color-scheme: dark){body{color:#fff}}
img,svg{max-width:100%;height:auto}
${scaleMode === "original" ? "body{width:max-content}" : ""}`;

/** 框裡的程式回報問題用的事件名稱（React 文件的錯誤顯示器也發這個）。 */
const PROBLEM_EVENT = "touka-artifact-problem";

/**
 * 預覽框裡的回報程式（ADR-0339），放在對話狀態的小幫手之後、成品的程式之前。
 *
 * - 一開始就把 `window.parent` 存進區域變數，成品改不到；先送「我在」（每次執行自己產生 run）。
 * - 記沒接住的錯誤、沒處理的 Promise 拒絕、被離線規則擋下的資源（只記主機名稱）、React 文件的錯誤
 *   顯示器；同一則只記一次，先設上限再送。
 * - `load` 之後等 REPORT_DELAY_MS 再回報一次。
 *
 * 成品的程式和它跑在同一個框裡，可以謊報或發假的問題事件；父層只認自己那個框，結果只當資料。
 */
export function buildCheckReporter(nonce: string): string {
  return `<script>
(function(){var P=window.parent,C=${JSON.stringify(CHECK_CHANNEL)},N=${JSON.stringify(nonce)},R=Math.random().toString(36).slice(2,12),L=[];
function post(o){o.channel=C;o.nonce=N;o.run=R;try{P.postMessage(o,"*");}catch(x){}}
function add(m){m=String(m).slice(0,${MAX_FRAME_PROBLEM_CHARS});if(L.length<${MAX_FRAME_PROBLEMS}&&L.indexOf(m)<0)L.push(m);}
window.addEventListener("error",function(e){add(e&&e.message?e.message:"Script error");});
window.addEventListener("unhandledrejection",function(e){var r=e&&e.reason;add("Unhandled promise rejection: "+(r&&r.message?r.message:String(r)));});
window.addEventListener(${JSON.stringify(PROBLEM_EVENT)},function(e){add(e&&e.detail);});
document.addEventListener("securitypolicyviolation",function(e){var h="";try{h=new URL(e.blockedURI).host;}catch(x){}add("Blocked by the offline preview policy ("+e.effectiveDirective+")"+(h?": "+h:""));});
post({type:"hello"});
window.addEventListener("load",function(){setTimeout(function(){post({type:"report",problems:L.slice()});},${REPORT_DELAY_MS});});
})();
</script>`;
}

/**
 * 框裡的 `window.toukaChat`（ADR-0348），放在回報程式前面：回報程式一送「我在」，父層就可能送狀態來。
 * `onState(fn)` 註冊時先給一次目前的值（預設待機、平常），之後每次變化都給 `{state, emotion}`，回傳取消函式。
 * 只認一開始存下的 `parent`、這個 nonce、名單內的值；名單由常數放進來。一個監聽出錯不影響其他的，
 * 錯誤留到下一個 task 再丟（回報程式記得到，靈魂下一輪看得到）。一般屬性（成品頂層寫
 * `const toukaChat` 不會整段 script 出錯）；成品可以不理或改掉它，影響只限它自己。
 * `touch(part)`（ADR-0348 修訂 B2）把點了哪個部位送給 parent；收不收、名單與句子都由頁面決定。
 *
 * 形象框（ADR-0351 PR 4，`avatar` 有給才有）多三樣：`window.toukaView` 是掛載時記住的檢視（沒有是 null）；
 * `onAssets(fn)` 收頁面送來的圖（只收第一次，轉成網址 `{名稱: 網址}`，已經收到時註冊就先給一次）；
 * `saveView(v)` 把檢視送給 parent（收不收、怎麼驗由頁面決定）。一般成品沒有這三樣。
 */
export function buildChatSignalHelper(nonce: string, avatar?: { view: AvatarView | null }): string {
  const avatarVars = avatar
    ? `,AC=${JSON.stringify(AVATAR_ASSETS_CHANNEL)},VC=${JSON.stringify(AVATAR_VIEW_CHANNEL)},A=null,AL=[],V=${escapeForScript(JSON.stringify(avatar.view))}`
    : '';
  const avatarSetup = avatar
    ? `window.toukaView=V?Object.freeze(V):null;
function giveA(f){try{f(A);}catch(x){setTimeout(function(){throw x;});}}
window.addEventListener("message",function(e){var d=e&&e.data;if(A||e.source!==P||!d||d.channel!==AC||d.nonce!==N||d.type!=="assets"||!d.assets||typeof d.assets!=="object")return;var m=Object.create(null);Object.keys(d.assets).forEach(function(k){var b=d.assets[k];if(b instanceof Blob)m[k]=URL.createObjectURL(b);});A=Object.freeze(m);AL.slice().forEach(giveA);});
`
    : '';
  const avatarApi = avatar
    ? `,onAssets:function(f){if(typeof f!=="function")return function(){};AL.push(f);if(A)giveA(f);return function(){var i=AL.indexOf(f);if(i>=0)AL.splice(i,1);};},saveView:function(v){try{P.postMessage({channel:VC,nonce:N,type:"view",view:v},"*");}catch(x){}}`
    : '';
  return `<script>
(function(){var P=window.parent,C=${JSON.stringify(CHAT_SIGNAL_CHANNEL)},T=${JSON.stringify(CHAT_TOUCH_CHANNEL)},N=${JSON.stringify(nonce)},S=${JSON.stringify(CHAT_SIGNAL_STATES)},E=${JSON.stringify(CHAT_EMOTIONS)},cur={state:S[0],emotion:E[0]},L=[]${avatarVars};
function give(f){try{f({state:cur.state,emotion:cur.emotion});}catch(x){setTimeout(function(){throw x;});}}
window.addEventListener("message",function(e){var d=e&&e.data;if(e.source!==P||!d||d.channel!==C||d.nonce!==N||d.type!=="state"||S.indexOf(d.state)<0||E.indexOf(d.emotion)<0)return;cur={state:d.state,emotion:d.emotion};L.slice().forEach(give);});
${avatarSetup}window.toukaChat=Object.freeze({onState:function(f){if(typeof f!=="function")return function(){};L.push(f);give(f);return function(){var i=L.indexOf(f);if(i>=0)L.splice(i,1);};},touch:function(p){P.postMessage({channel:T,nonce:N,type:"touch",part:String(p)},"*");}${avatarApi}});
})();
</script>`;
}

/** 純 HTML/SVG 片段預覽文件（WebRenderer 用；維持既有行為，改吃共用 CSP）。 */
export function buildWebSrcDoc(content: string, scaleMode: "fit" | "original", nonce: string): string {
  return `<!DOCTYPE html>
<html><head>
<meta charset="UTF-8">
<meta http-equiv="Content-Security-Policy" content="${ARTIFACT_CSP}">
${buildChatSignalHelper(nonce)}
${buildCheckReporter(nonce)}
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<style>${SHARED_BODY_STYLE(scaleMode)}</style>
</head><body>
${content}
</body></html>`;
}

/** ReactRenderer 在 iframe 內顯示錯誤訊息用的本地化字串（由父層 t() 傳入注入）。 */
export interface ReactDocMessages {
  /** 找不到可渲染的元件（無 export default、無 App）。 */
  noComponent: string;
  /** 不支援匯入外部模組的前綴（後接模組名）。 */
  noImportPrefix: string;
  /** React runtime 未載入。 */
  runtimeUnavailable: string;
}

/**
 * 組裝互動式 React artifact 的 iframe srcdoc（純函式、可單元測試）。
 *
 * 順序：error 顯示器 → 預建 runtime（設 window.React / __touka_mount）→ commonjs shim
 * （module/exports/require）＋ 轉譯後使用者碼 ＋ 掛載。require 只在名稱完全是 `react` 時交出框裡
 * 已載入的 React（`import React from 'react'` 轉譯後就是它；ADR-0114 修訂），React 沒載入就丟
 * runtime 錯誤；其他名稱（含 `react/jsx-runtime`、`react-dom`）一律丟離線錯誤。
 * runtime 與使用者碼皆過 `escapeForScript` 防 `</script>` 逸出。
 */
export function buildReactSrcDoc(opts: {
  runtime: string;
  code: string;
  scaleMode: "fit" | "original";
  messages: ReactDocMessages;
  /** 這次渲染的 nonce（回報程式用，ADR-0339）。 */
  nonce: string;
  /** 形象框才有（ADR-0351 PR 4）：小幫手多送圖與記住檢視。 */
  avatar?: { view: AvatarView | null };
}): string {
  const rt = escapeForScript(opts.runtime);
  const code = escapeForScript(opts.code);
  // 訊息經 JSON.stringify 注入 inline <script>；JSON.stringify 不轉義 `/`，故仍先過
  // escapeForScript 防萬一 i18n 文案含 </script>（縱深防禦，escapeForScript 冪等；ADR-0114 複審）。
  const m = {
    noComponent: escapeForScript(opts.messages.noComponent),
    noImportPrefix: escapeForScript(opts.messages.noImportPrefix),
    runtimeUnavailable: escapeForScript(opts.messages.runtimeUnavailable),
  };
  return `<!DOCTYPE html>
<html><head>
<meta charset="UTF-8">
<meta http-equiv="Content-Security-Policy" content="${ARTIFACT_CSP}">
${buildChatSignalHelper(opts.nonce, opts.avatar)}
${buildCheckReporter(opts.nonce)}
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<style>${SHARED_BODY_STYLE(opts.scaleMode)}
#__artifact_error{display:none;white-space:pre-wrap;font-family:monospace;font-size:12px;color:#dc2626;padding:8px;border:1px solid #dc262633;border-radius:6px}</style>
</head><body>
<div id="root"></div>
<div id="__artifact_error"></div>
<script>
window.__artifactError=function(m){window.dispatchEvent(new CustomEvent(${JSON.stringify(PROBLEM_EVENT)},{detail:String(m)}));var e=document.getElementById("__artifact_error");if(e){e.style.display="block";e.textContent=String(m);}var r=document.getElementById("root");if(r)r.style.display="none";};
window.onerror=function(m){window.__artifactError(m);return true;};
</script>
<script>${rt}</script>
<script>
(function(){"use strict";
var module={exports:{}};var exports=module.exports;
function require(n){if(n==="react"){if(window.React)return window.React;throw new Error(${JSON.stringify(m.runtimeUnavailable)});}throw new Error(${JSON.stringify(m.noImportPrefix)}+n);}
try{
${code}
var C=module.exports.default||module.exports.App||(typeof App!=="undefined"?App:null);
if(!C){window.__artifactError(${JSON.stringify(m.noComponent)});return;}
if(!window.React||!window.__touka_mount){window.__artifactError(${JSON.stringify(m.runtimeUnavailable)});return;}
window.__touka_mount(window.React.createElement(C),document.getElementById("root"));
}catch(e){window.__artifactError(e&&e.message?e.message:String(e));}
})();
</script>
</body></html>`;
}
