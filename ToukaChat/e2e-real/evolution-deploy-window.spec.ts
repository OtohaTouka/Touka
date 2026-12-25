import { expect, test, type Locator, type Page } from "@playwright/test";
import {
  adminLogin,
  createChat,
  createSoul,
  disableHooks,
  mcpServers,
  rejectTerminalApproval,
  removeMcpServer,
  sessionActivity,
  stopChat,
  terminalHistory,
} from "./lib/api";
import { EVOLVED_CODE, EVOLVED_NAME, EVOLVED_PACKAGE, EVOLVED_SKILL, evolveRequest, MCP_SERVER } from "./lib/constants";
import { resetRecorders, sandboxToolText } from "./lib/control";
import { afterToolReply, approveButton, lastToolResultForModel } from "./lib/hook_checks";
import { clickChatInList, loginInBrowser, openChat, sendMessage, shot } from "./lib/ui";

// 靈魂自己寫的工具要部署時的視窗（ADR-0275 2026-12-25 修訂）：真的建環境、真的試跑、真的核准後重建。
// 不連網：程式只用標準函式庫，套件只列新環境裡本來就有的 pip，後端另外設了 PIP_NO_INDEX（lib/backend.ts）。
// 部署完會不會馬上啟動看那台機器的隔離（Windows 不會，要人到設定頁按），所以只看有沒有登記；最後從設定刪掉。

const SOUL = "EvolveSoul";
const CHAT = "evolution-deploy";
/** 建環境加試跑，或核准後重建：平常 6 秒左右，機器忙時留寬一點。 */
const BUILD_TIMEOUT_MS = 60_000;

/** 按掉一般審批卡；照標題認是哪個工具的，等它收掉，才不會按到上一張。 */
async function approveCard(page: Page, tool: string): Promise<void> {
  const title = page.getByText(`此調用需要你的批准：${tool}`, { exact: true });
  await expect(title).toBeVisible({ timeout: 30_000 });
  await approveButton(page).click();
  await expect(title).toHaveCount(0);
}

const packages = (dialog: Locator) =>
  dialog.getByRole("heading", { name: "要安裝的 Python 套件" }).locator("xpath=following-sibling::pre");

test("部署自己寫的工具：視窗列出套件或說沒有，拒絕不登記，核准後重建並登記", async ({ page }, info) => {
  const token = await adminLogin();
  await disableHooks(token);
  await resetRecorders();
  await createSoul(token, SOUL, ["evolution_define", "evolution_implement_and_verify"]);
  await createChat(token, { id: CHAT, title: "自己寫工具", agentId: SOUL });
  const registered = async () => (await mcpServers(token)).map((server) => server.name);
  await loginInBrowser(page);
  await openChat(page);
  await clickChatInList(page, "自己寫工具");
  try {
    await sendMessage(page, evolveRequest());
    await approveCard(page, "evolution_define");

    await approveCard(page, "evolution_implement_and_verify");
    const dialog = page.getByRole("dialog");
    await expect(packages(dialog)).toHaveText("沒有要安裝的套件。", { timeout: BUILD_TIMEOUT_MS });
    await expect(packages(dialog)).toBeInViewport({ ratio: 1 }); // 核准按鈕一直看得到，清單也要不捲動就看得到
    await shot(page, info, "no-packages", packages(dialog));
    const request = (await terminalHistory(token)).findLast(
      (event) => event.type === "skill_creation_approval_request" && event.skill_id === EVOLVED_SKILL,
    );
    // 「下次再說」只關視窗，後端會一直等：先關再用 API 拒絕
    await dialog.getByRole("button", { name: "下次再說", exact: true }).click();
    await expect(dialog).toHaveCount(0);
    await rejectTerminalApproval(token, String(request?.id));

    await approveCard(page, "evolution_implement_and_verify");
    expect(await lastToolResultForModel()).toContain("Rejected: User denied");
    expect(await registered()).toEqual([MCP_SERVER]);
    await expect(packages(dialog)).toHaveText(EVOLVED_PACKAGE, { timeout: BUILD_TIMEOUT_MS });
    await expect(dialog).toContainText(EVOLVED_NAME);
    await expect(dialog.locator("pre").last()).toHaveText(EVOLVED_CODE);
    await shot(page, info, "window-top");
    await shot(page, info, "packages", packages(dialog));

    await dialog.getByRole("button", { name: "確認授權並安裝", exact: true }).click();
    await expect(page.getByText("已核准，正在重新安裝環境。完成或失敗都會寫在對話裡。")).toBeVisible();
    await expect(dialog).toHaveCount(0);
    await shot(page, info, "approved");
    await expect(afterToolReply(page)).toBeVisible({ timeout: BUILD_TIMEOUT_MS });
    expect(await lastToolResultForModel()).toContain(`Evolution Success: Capability '${EVOLVED_NAME}'`);
    expect(await registered()).toEqual([MCP_SERVER, EVOLVED_SKILL]);
    // 真的重建過：重建只把識別碼與視窗上的名稱寫回提案，沒重建的話說明與 schema 還在
    expect(JSON.parse(sandboxToolText(EVOLVED_SKILL, "spec.json"))).toEqual({ id: EVOLVED_SKILL, name: EVOLVED_NAME });
  } finally {
    await Promise.allSettled([stopChat(token, CHAT)]);
    await Promise.allSettled([removeMcpServer(token, EVOLVED_SKILL)]); // 沒拿掉的話下面會失敗
  }
  // 後端是整批共用的：只剩原本那台，而且重新連上了
  await expect
    .poll(async () => (await mcpServers(token)).map(({ name, status }) => [name, status]))
    .toEqual([[MCP_SERVER, "connected"]]);
  await expect.poll(async () => (await sessionActivity(token)).streams).toEqual([]);
});
