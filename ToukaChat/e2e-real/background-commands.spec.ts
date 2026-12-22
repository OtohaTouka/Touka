import { expect, test, type Page } from "@playwright/test";
import { PASSWORD } from "./lib/activity";
import { adminLogin, createSoul, createUser, disableHooks } from "./lib/api";
import { FAKE_KEY_IN_OUTPUT, longCommandRequest, shortCommandRequest } from "./lib/constants";
import { modelCalls, resetRecorders } from "./lib/control";
import { approveButton } from "./lib/hook_checks";
import { loginInBrowser, newChatWith, openChat, reloadAndSettle, sendMessage, shot } from "./lib/ui";

// 背景指令列在最新訊息下面、一條一條停（ADR-0363 PR 2b）：真的開行程，跑 300 秒，測試自己停掉。
// 跑完的多留 10 分鐘、標出結束碼，靈魂在下一個工具結果或下一輪知道（ADR-0365）。

const SOUL = "BackgroundCommandSoul";

const dock = (page: Page) => page.getByRole("region", { name: "背景指令" });
const rows = (page: Page) => dock(page).getByRole("listitem");
const stopButton = (page: Page) => page.getByTitle("停止", { exact: true });

/** 這一輪真的結束：停止鈕只在送出中出現。 */
async function replyDone(page: Page): Promise<void> {
  await expect(stopButton(page)).toHaveCount(0, { timeout: 30_000 });
}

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

test("跑完的留在清單、標出結束碼，下一輪靈魂知道", async ({ page }, info) => {
  const adminToken = await adminLogin();
  await disableHooks(adminToken);
  await resetRecorders();
  const soul = "FinishedCommandSoul";
  await createSoul(adminToken, soul, ["execute_command"]);
  const email = "finished-commands@touka.io";
  await createUser(adminToken, email, PASSWORD, [soul]);
  await loginInBrowser(page, email, PASSWORD);
  await openChat(page);
  await newChatWith(page, soul);

  await sendMessage(page, shortCommandRequest("third"));
  await approveButton(page).click();
  await expect(dock(page)).toContainText("結束碼 3", { timeout: 30_000 });
  await expect(dock(page)).toContainText("third");
  await expect(dock(page)).not.toContainText(FAKE_KEY_IN_OUTPUT);
  await expect(rows(page).first().getByRole("button")).toHaveCount(0); // 結束的停不了
  await replyDone(page);
  await shot(page, info, "finished", dock(page));

  await sendMessage(page, "E2E 下一輪：剛才的指令怎麼樣了");
  await replyDone(page);
  // 第一輪之後沒有別的工具結果：下一輪 <continuity> 的一行說了，而且只說一次
  const notice = /([0-9a-f]{8}): failed, exit code 3/;
  const calls = await modelCalls();
  const told = calls.filter((call) => notice.test(call.lastText));
  expect(told).toHaveLength(1);
  expect(told[0].lastRole).toBe("user");
  const line = told[0].lastText.split("\n").find((each) => notice.test(each)) ?? "";
  expect(line).toContain("Background commands you started in this conversation");
  expect(line).not.toContain(FAKE_KEY_IN_OUTPUT);
  expect(line).not.toContain("echo");
  const executionId = line.match(notice)?.[1] ?? "";
  const handles = calls.filter((call) => call.lastRole === "tool");
  expect(handles.some((call) => call.lastText.includes(executionId))).toBe(true);
});
