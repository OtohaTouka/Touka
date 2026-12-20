/**
 * ToukaBridge - 統一的 IDE 與 Web 通訊適配器
 * 
 * 這裡擔任了系統的 Adapter 層，將 VS Code 專屬的 postMessage 
 * 與 Web 端的 Event 通訊邏輯隔離。
 */

export interface BridgeMessage {
  command?: string;
  type?: string;
  [key: string]: unknown;
}

/** VS Code webview 注入的最小 API 介面 */
interface VsCodeApi {
  postMessage: (message: unknown) => void;
}

/**
 * 判斷目前是否運行於 VS Code 擴充功能環境中
 */
export const isIDE = (): boolean => {
  if (typeof window === 'undefined') return false;
  return !!(window as unknown as { vscode?: VsCodeApi }).vscode;
};

/**
 * 向環境（IDE 或 Web）發送訊息
 */
export const postToBridge = (message: BridgeMessage) => {
  if (isIDE()) {
    const vscode = (window as unknown as { vscode?: VsCodeApi }).vscode;
    if (vscode && typeof vscode.postMessage === 'function') {
      vscode.postMessage(message);
    }
  } else {
    // Web 模式下的自定義事件處理（若有需要讓其他組件監聽）
    if (typeof window !== 'undefined') {
      window.dispatchEvent(new CustomEvent('touka_bridge_message', { detail: message }));
    }
  }
};

/**
 * 「套用到專案」：把內容送給 VS Code 那一側；瀏覽器裡沒有對象（後端沒有這個功能），回 false，按鈕也不出現。
 * 目前沒有地方用得到：擴充功能用自己的畫面，不載入這個前端，而且它認的是 `type`、不是 `command`。
 */
export const bridgeApplyArtifact = (artifact: { content: string; title: string; type: string }): boolean => {
  if (!isIDE()) return false;
  postToBridge({ command: 'touka.applyArtifact', ...artifact });
  return true;
};
