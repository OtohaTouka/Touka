import { expect, test, type Page } from "@playwright/test";
import { PASSWORD } from "./lib/activity";
import { adminLogin, createSoul, createUser, disableHooks } from "./lib/api";
import { FAKE_KEY_IN_OUTPUT, longCommandRequest } from "./lib/constants";
import { resetRecorders } from "./lib/control";
import { approveButton } from "./lib/hook_checks";
import { loginInBrowser, newChatWith, openChat, reloadAndSettle, sendMessage, shot } from "./lib/ui";

// 背景指令列在最新訊息下面、一條一條停（ADR-0363 PR 2b）：真的開行程，跑 300 秒，測試自己停掉。

const SOUL = "BackgroundCommandSoul";

const dock = (page: Page) => page.getByRole("region", { name: "背景指令" });
const rows = (page: Page) => dock(page).getByRole("listitem");
const stopButton = (page: Page) => page.getByTitle("停止", { exact: true });

async function runInBackground(page: Page, word: string): Promise<void> {
  await sendMessage(page, longCommandRequest(word));
  await approveButton(page).click();
  await expect(dock(page)).toContainText(word, { timeout: 30_000 });
}

test("列出還在跑的、重新整理後還在，停掉一條另一條照跑", async ({ page }, info) => {
  const adminToken = await adminLogin();
  await disableHooks(adminToken);
  await resetRecorders();
  await createSoul(adminToken, SOUL, ["execute_command"]);
  const email = "background-commands@touka.io";
  await createUser(adminToken, email, PASSWORD, [SOUL]);
  await loginInBrowser(page, email, PASSWORD);
  await openChat(page);
  await newChatWith(page, SOUL);

  await runInBackground(page, "first");
  await expect(stopButton(page)).toHaveCount(0, { timeout: 30_000 }); // 這一輪結束了，指令還在跑
  await runInBackground(page, "second");
  await expect(rows(page)).toHaveCount(2);
  await expect(rows(page).first()).toContainText("還在跑：first"); // 最後一行輸出
  await expect(dock(page)).not.toContainText(FAKE_KEY_IN_OUTPUT);
  await shot(page, info, "two-running", dock(page));

  await reloadAndSettle(page);
  await expect(rows(page)).toHaveCount(2, { timeout: 20_000 });
  await rows(page).first().getByRole("button").click();
  await expect(rows(page)).toHaveCount(1);
  await expect(rows(page)).toContainText("second");
  await shot(page, info, "one-left", dock(page));

  await rows(page).first().getByRole("button").click();
  await expect(dock(page)).toHaveCount(0);
});
