import { expect, test, type Page, type TestInfo } from "@playwright/test";
import { adminLogin, autonomyConfig, createChat, createSoul, disableHooks, savedSnapshot, setRelaxation, stopChat } from "./lib/api";
import { chainedCommandRequest } from "./lib/constants";
import { modelCalls, resetRecorders, sandboxHasFile } from "./lib/control";
import { approveButton } from "./lib/hook_checks";
import { clickChatInList, loginInBrowser, openChat, openSideMenu, sendMessage, shot } from "./lib/ui";

// ADR-0379：YOLO 的串接。沙盒沒有執行器，「真的直接跑」由 Linux 整合測試驗
// （tests/integration/test_isolation_linux.py）。這裡驗看得到的事：設定頁的開關存得住；沒有執行器時，開關
// 開或關都照舊要人按、拒絕後什麼都沒做，靈魂讀到的也是「每一條都會跳卡」，不說哪種串接會跑（ADR-0316）。

const SOUL = "YoloChainSoul";
const SWITCH = "YOLO 可以把指令串在一起跑";
/** 沒有執行器時卡片上的說法：Windows 是「未隔離」，Linux（CI）還有檔案隔離，是「隔離降級」。 */
const NO_EXECUTOR = /^(未隔離|隔離降級)$/;
/** 給靈魂看的英文（prompt_blocks.py）：前兩句是有執行器時開著、關掉的說法，這裡都不該出現。 */
const CHAINS_RUN = "plain commands joined by ;, && or || run in the executor as they are";
const CHAINS_DO_NOT_RUN = "Shell commands that chain or embed other commands";
const EVERY_ONE_ASKS = "every execute_command call shows an approval card";
/** 執行器裡有哪些程式可用（ADR-0388）；沒有執行器時說了就是錯的。 */
const EXECUTOR_NOTE = "<execution_environment>";

/**
 * 新的一段對話換成 YOLO，叫靈魂下一條串接的指令：跳出要人按的卡，拒絕，確定沒有跑。回傳靈魂那一輪讀到的文字。
 * 一段對話只問一次：假模型每則都用同一個呼叫編號，第二次的卡會少了隔離那一塊。
 */
async function askForChain(page: Page, info: TestInfo, token: string, name: string): Promise<string> {
  const title = `串接 ${name}`;
  await createChat(token, { id: name, title, agentId: SOUL });
  await openChat(page);
  await clickChatInList(page, title);
  await page.getByRole("button", { name: "Manual", exact: true }).click();
  await page.getByRole("menuitem", { name: /^YOLO/ }).click();
  const confirm = page.getByRole("button", { name: "啟用 YOLO", exact: true });
  await confirm.click();
  await expect(confirm).toHaveCount(0); // 提示收起時會搶一下焦點，那一刻填的字會不見
  await expect.poll(async () => (await savedSnapshot(token, name)).session.auth_level).toBe("YOLO");
  await resetRecorders();
  try {
    await sendMessage(page, chainedCommandRequest(name));
    await expect(approveButton(page)).toBeVisible({ timeout: 30_000 });
    await expect(page.getByText(NO_EXECUTOR)).toBeVisible();
    await shot(page, info, `${name}-card`, approveButton(page));
    expect(sandboxHasFile(name)).toBe(false);
    await page.getByRole("button", { name: "拒絕", exact: true }).click();
    await expect(page.getByText("已拒絕", { exact: true })).toBeVisible();
    await expect(page.getByTitle("停止", { exact: true })).toHaveCount(0); // 這一輪結束了
    expect(sandboxHasFile(name)).toBe(false);
    return (await modelCalls())[0].allText;
  } finally {
    await Promise.allSettled([stopChat(token, name)]);
  }
}

test("YOLO 的串接：開關存得住；沒有執行器時開或關都要人按，靈魂讀到的也是這樣", async ({ page }, info) => {
  const token = await adminLogin();
  await disableHooks(token);
  await createSoul(token, SOUL, ["execute_command"]);
  const before = await autonomyConfig(token);
  await loginInBrowser(page);
  try {
    const whenOn = await askForChain(page, info, token, "yolo-chain-on");
    expect(whenOn).toContain(EVERY_ONE_ASKS);
    expect(whenOn).not.toContain(CHAINS_RUN);
    expect(whenOn).not.toContain(CHAINS_DO_NOT_RUN);
    expect(whenOn).not.toContain(EXECUTOR_NOTE);

    await openSideMenu(page);
    await page.getByRole("menuitem", { name: "設定", exact: true }).click();
    await page.getByText("系統管理", { exact: true }).first().click();
    await page.getByText("安全設定", { exact: true }).first().click();
    const toggle = page.getByRole("switch", { name: SWITCH, exact: true });
    await expect(toggle).toBeChecked(); // 預設開
    await toggle.click();
    const saved = page.waitForResponse((response) => /\/autonomy$/.test(response.url()) && response.request().method() === "POST");
    await page.getByRole("button", { name: "儲存開關", exact: true }).click();
    expect((await saved).status()).toBe(200);
    await expect(toggle).not.toBeChecked();
    await shot(page, info, "switch-off", toggle);
    expect(await autonomyConfig(token)).toEqual({ ...before, relaxations: { ...before.relaxations, yolo_chains: false } });

    const whenOff = await askForChain(page, info, token, "yolo-chain-off");
    expect(whenOff).toContain(EVERY_ONE_ASKS);
    expect(whenOff).not.toContain(CHAINS_RUN);
    expect(whenOff).not.toContain(CHAINS_DO_NOT_RUN);
  } finally {
    await setRelaxation(token, "yolo_chains", true); // 後端是整批共用的，一定要還原
  }
});
