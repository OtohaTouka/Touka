import { expect, test } from "@playwright/test";
import { adminLogin, createChat, createProject, createSoul } from "./lib/api";
import { FAKE_AFTER_TOOL_REPLY, projectReadRequest } from "./lib/constants";
import { modelCalls, moveToComputer, resetRecorders, sandboxHasFile } from "./lib/control";
import { clickChatInList, loginInBrowser, sendMessage, shot } from "./lib/ui";

// 專案的資料夾在使用者的電腦上（ADR-0378）：靈魂一開始就知道在哪裡；在 Touka 裡跑指令、讀專案檔案
// 都直接被拒絕並說原因，不跳審批卡，也不會改在別的地方做。

const PROJECT = "on-computer-project";
const SOUL = "OnComputerSoul";
const TITLE = "資料夾在電腦上的專案";
const MADE = "e2e-made-in-the-wrong-place.txt";
const SEED_EPOCH_MS = 1_790_000_000_000;
const REFUSED = "is on its owner's computer, not in Touka, so Touka cannot read";

test("專案在使用者的電腦上：靈魂知道在哪裡，Touka 裡的指令和專案檔案都說原因", async ({ page }, info) => {
  const admin = await adminLogin();
  await createProject(admin, PROJECT, "ComfyUI 專案", PROJECT);
  moveToComputer(PROJECT, ["models", "ComfyUI"], "ComfyUI");
  await createSoul(admin, SOUL, ["read", "execute_command", "local_files", "local_terminal"]);
  await createChat(admin, { id: "on-computer-chat", title: TITLE, agentId: SOUL, projectId: PROJECT, updatedAt: SEED_EPOCH_MS });
  await loginInBrowser(page);
  await clickChatInList(page, TITLE);

  for (const request of [`E2E_CALL_DYNAMIC_COMMAND:${MADE} 請跑指令`, projectReadRequest("a.txt")]) {
    await resetRecorders();
    await sendMessage(page, request);
    await expect.poll(async () => (await modelCalls()).filter((call) => !call.reviewer).length).toBeGreaterThanOrEqual(2);
    const [first, second] = (await modelCalls()).filter((call) => !call.reviewer).map((call) => call.allText);
    expect(first).toContain("This project's folder is on the user's computer, not in Touka.");
    expect(first).toMatch(/ComfyUI\W+ \(main\), \W*models/);
    expect(second).toContain(REFUSED);
    await expect(page.getByText(FAKE_AFTER_TOOL_REPLY).last()).toBeVisible();
    await expect(page.getByRole("button", { name: "批准", exact: true })).toHaveCount(0);
  }
  expect(sandboxHasFile(MADE)).toBe(false);
  await shot(page, info, "answered");
});
