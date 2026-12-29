import fs from "node:fs";
import path from "node:path";
import { expect, test, type Page, type TestInfo } from "@playwright/test";
import { newSoulAccount, PASSWORD, seedChats } from "./lib/activity";
import { adminLogin, awakenSoulOf, createProject, createSoul, disableHooks, savedMessages, waitForFinished, type SavedMessage } from "./lib/api";
import { ENV_SANDBOX_ROOT, FAKE_AFTER_TOOL_REPLY, FAKE_TEXT_REPLY } from "./lib/constants";
import { holdModelCall, modelCalls, modelHolding, moveToProjectSpace, receivedFor, releaseModel, resetRecorders } from "./lib/control";
import { BLOCK_REASON, hookUrl } from "./lib/hook_sink";
import { addHttpHook, clickChatInList, enableHooks, expectNoSaveNotice, loginInBrowser, openChat, openHooksTab, saveHooks, sendMessage, shot } from "./lib/ui";

// 心跳到的時候這段對話有一輪在跑：什麼都不寫，那一輪收尾之後自己跑；人那一則的步驟還在。
// 那一輪被 hook 擋下時，先等畫面把那一則從對話拿掉再跑。
// 專案對話的心跳看得到專案說明與專案自己的 AGENTS.md（ADR-0386）。

const PROMPT = "實際驗證：排到這一輪之後的心跳";

let adminToken = "";

test.beforeAll(async () => {
  adminToken = await adminLogin();
});

test.afterEach(async () => {
  await releaseModel();
});

/** 照順序的那條線（從最後寫的往回走）。 */
function line(saved: SavedMessage[]): SavedMessage[] {
  const byId = new Map(saved.map((message) => [message.id, message]));
  const parents = new Set(saved.map((message) => message.parentId));
  const path_: SavedMessage[] = [];
  for (let at = saved.find((message) => !parents.has(message.id)); at; at = byId.get(at.parentId ?? "")) path_.unshift(at);
  return path_;
}

/** 三張：淺色、深色、手機寬。只在沒有回覆在跑時用：收起抽屜按的 Esc 在回覆中是停止。 */
async function shots(page: Page, info: TestInfo, step: string): Promise<void> {
  for (const theme of ["light", "dark"]) {
    await page.evaluate((newValue) => window.dispatchEvent(new StorageEvent("storage", { key: "touka_theme_mode", newValue })), theme);
    await expect(page.locator("html")).toHaveClass(new RegExp(`(^| )${theme}( |$)`));
    await shot(page, info, `${step}-${theme}`);
  }
  await page.setViewportSize({ width: 375, height: 812 });
  await expect(page.getByRole("dialog")).toBeVisible(); // 對話清單的抽屜
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(page.getByRole("main").getByText(FAKE_TEXT_REPLY, { exact: true }).first()).toBeVisible();
  await shot(page, info, `${step}-phone`);
}

test("人的一輪還在跑時叫醒：先不寫，那一輪收尾之後自己跑，人那一則的步驟還在", async ({ page }, info) => {
  const id = "deferred-a";
  const soul = "DeferSoul";
  const { email, token } = await newSoulAccount(adminToken, "deferred", [soul]);
  await seedChats(token, [{ id, title: "延後甲", agentId: soul, updatedAt: 1 }]);
  await loginInBrowser(page, email, PASSWORD);
  await clickChatInList(page, "延後甲");
  await resetRecorders();
  await holdModelCall(2); // 第一次叫工具，第二次（工具做完之後）扣住

  await sendMessage(page, "E2E_CALL_READ:deferred-note.txt");
  await modelHolding();
  const before = await savedMessages(token, id);
  const answer = await awakenSoulOf(soul, { sessionId: id, initPrompt: PROMPT });
  expect(answer).toMatchObject({ status: "deferred", session_id: id });
  expect(await savedMessages(token, id)).toEqual(before);
  expect(JSON.stringify(before)).not.toContain(PROMPT);
  await shot(page, info, "waiting");

  await releaseModel();
  await waitForFinished(token, id); // 沒有再按、沒有再叫：自己跑的
  const saved = line(await savedMessages(token, id));
  expect(saved.map((message) => message.role)).toEqual(["user", "assistant", "user", "assistant"]);
  const [, mine, prompt, pulse] = saved;
  expect(mine.content).toContain(FAKE_AFTER_TOOL_REPLY);
  expect(mine.steps).toHaveLength(1);
  expect(mine.interrupted ?? false).toBe(false);
  expect(prompt.content).toContain(PROMPT);
  expect(prompt.content).toMatch(/原本是 \d\d:\d\d，那時這段對話有一輪在跑，延到現在。/);
  expect(pulse.content).toBe(FAKE_TEXT_REPLY);
  // 畫面自己跟上，不用按 F5
  await expect(page.getByRole("main").getByText(FAKE_TEXT_REPLY, { exact: true }).first()).toBeVisible();
  await expectNoSaveNotice(page);
  await shots(page, info, "after");
});

test("訊息被 hook 擋下時有心跳在等：畫面先拿掉那一則，心跳才開跑", async ({ page }, info) => {
  const id = "deferred-blocked";
  const soul = "DeferBlockedSoul";
  const marker = "這句被擋下，心跳不該讀到";
  await createSoul(adminToken, soul);
  await seedChats(adminToken, [{ id, title: "擋下的那句", agentId: soul, updatedAt: 1 }]);
  await loginInBrowser(page);
  await openHooksTab(page);
  await enableHooks(page);
  await addHttpHook(page, "UserPromptSubmit", { url: hookUrl("block_prompt_slowly"), name: "e2e-slow-block" });
  await saveHooks(page);
  try {
    await openChat(page);
    await clickChatInList(page, "擋下的那句");
    await resetRecorders();
    await sendMessage(page, marker);
    await expect.poll(async () => (await receivedFor("UserPromptSubmit")).length).toBe(1);
    expect(await awakenSoulOf(soul, { sessionId: id, initPrompt: PROMPT })).toMatchObject({ status: "deferred" });
    await expect(page.getByText(BLOCK_REASON).first()).toBeVisible();
    await waitForFinished(adminToken, id);
  } finally {
    await disableHooks(adminToken);
  }
  const saved = line(await savedMessages(adminToken, id));
  expect(saved.map((message) => message.role)).toEqual(["user", "assistant"]);
  expect(saved[0].content).toContain(PROMPT);
  expect(JSON.stringify(await savedMessages(adminToken, id))).not.toContain(marker);
  const calls = (await modelCalls()).filter((call) => !call.reviewer);
  expect(calls).toHaveLength(1);
  expect(calls[0].allText).not.toContain(marker);
  await expect(page.getByRole("main").getByText(FAKE_TEXT_REPLY, { exact: true }).first()).toBeVisible();
  await expectNoSaveNotice(page);
  await shots(page, info, "blocked");
});

test("專案對話的心跳：送給模型的有專案說明與專案自己的規則", async ({ page }, info) => {
  const id = "deferred-project-chat";
  const project = "deferred-project";
  const soul = "DeferProjectSoul";
  // 沙盒的位置一般帳號的靈魂不能用，所以對話、專案、靈魂都是管理員自己的
  await createSoul(adminToken, soul);
  await createProject(adminToken, project, "心跳看得到的專案");
  moveToProjectSpace(project);
  const folder = path.join(process.env[ENV_SANDBOX_ROOT] ?? "", "workspace", "touka-projects", project);
  fs.writeFileSync(path.join(folder, "AGENTS.md"), "E2E-HEARTBEAT-RULE\n");
  await seedChats(adminToken, [{ id, title: "專案的心跳", agentId: soul, projectId: project, updatedAt: 1 }]);
  await resetRecorders();

  await awakenSoulOf(soul, { sessionId: id, initPrompt: PROMPT });
  await waitForFinished(adminToken, id);
  const [sent] = (await modelCalls()).filter((call) => !call.reviewer);
  expect(sent.allText).toContain("心跳看得到的專案");
  expect(sent.allText.match(/E2E-HEARTBEAT-RULE/g)).toHaveLength(1);
  expect(sent.allText).toContain("Nobody is present in this run, so commands cannot run in this project");
  expect(sent.lastText).toContain("this conversation's project context is included");

  await loginInBrowser(page);
  await clickChatInList(page, "專案的心跳");
  await expect(page.getByRole("main").getByText(FAKE_TEXT_REPLY, { exact: true }).first()).toBeVisible();
  await shot(page, info, "project");
});
