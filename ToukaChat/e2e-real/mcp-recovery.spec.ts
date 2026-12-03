import { expect, test, type Page } from "@playwright/test";
import { adminLogin, disableHooks } from "./lib/api";
import { MCP_FORM_MESSAGE, mcpRequest } from "./lib/constants";
import { modelCalls, resetRecorders } from "./lib/control";
import { approveButton } from "./lib/hook_checks";
import {
  armMcpAbort,
  breakMcpViaHealthCheck,
  cleanUpMcp,
  ensureMcpConnected,
  mcpAbortArmed,
  mcpLostLines,
  waitForMcpLost,
} from "./lib/mcp";
import { composer, loginInBrowser, openChat, selectSoul, sendMessage, shot } from "./lib/ui";

// 產品的 MCP 連線斷了不會自己重連，要按重新啟動（ADR-0295 決定 15）。這支釘住這個現況，
// 也驗證測試端的重連只在確實斷線時發生。之後產品改成自動重連時要改這支。

const PERSON_ANSWER = "實際驗證：斷線後的答案";

let adminToken = "";

test.beforeEach(async ({ page }) => {
  adminToken = await adminLogin();
  await disableHooks(adminToken);
  await resetRecorders();
  await loginInBrowser(page);
});

test.afterEach(async ({ page: _page }, info) => {
  await cleanUpMcp(adminToken, info);
});

function submitButton(page: Page) {
  return page.getByRole("button", { name: "送出並繼續" });
}

/** 請靈魂用 MCP 工具；有審批卡就按批准，表單出現就填好送出。 */
async function useMcpTool(page: Page): Promise<void> {
  await sendMessage(page, mcpRequest());
  await expect
    .poll(async () => {
      if (await approveButton(page).isVisible()) await approveButton(page).click();
      return submitButton(page).isVisible();
    })
    .toBe(true);
  await expect(page.getByText(MCP_FORM_MESSAGE).first()).toBeVisible();
  await page.getByRole("textbox", { name: "答案" }).fill(PERSON_ANSWER);
  await submitButton(page).click();
  await composer(page).waitFor();
  const forModel = (await modelCalls()).filter((call) => call.lastRole === "tool").pop();
  expect(forModel?.lastText).toContain(PERSON_ANSWER);
}

test("健康檢查時斷線：產品停在失聯，重新啟動後工具照常用", async ({ page }, info) => {
  await ensureMcpConnected(adminToken, info);
  await breakMcpViaHealthCheck(adminToken);
  await ensureMcpConnected(adminToken, info);

  await openChat(page);
  await selectSoul(page);
  await useMcpTool(page);
  await shot(page, info, "after-reconnect");
});

test("工具呼叫中斷線：這次工具失敗、產品停在失聯，重新啟動後工具照常用", async ({ page }, info) => {
  await ensureMcpConnected(adminToken, info);
  await openChat(page);
  await selectSoul(page);

  const linesBefore = mcpLostLines();
  await armMcpAbort("tools/call");
  await sendMessage(page, mcpRequest());
  await expect
    .poll(async () => {
      if (await approveButton(page).isVisible()) await approveButton(page).click();
      return mcpLostLines();
    })
    .toBeGreaterThan(linesBefore);
  expect(await mcpAbortArmed()).toBe(false);
  await waitForMcpLost(adminToken, linesBefore);
  // 這次的工具結果（失敗）回到模型、畫面閒置，表單沒有跳出來
  await expect.poll(async () => (await modelCalls()).some((call) => call.lastRole === "tool")).toBe(true);
  await composer(page).waitFor();
  await expect(submitButton(page)).toHaveCount(0);

  await ensureMcpConnected(adminToken, info);
  await useMcpTool(page);
});
