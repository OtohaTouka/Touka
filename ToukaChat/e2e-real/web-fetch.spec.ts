import { expect, test } from "@playwright/test";
import { adminLogin, createChat, createSoul } from "./lib/api";
import { FAKE_AFTER_TOOL_REPLY, fetchMadeUpRequest, fetchRequest } from "./lib/constants";
import { modelCalls, resetRecorders } from "./lib/control";
import { clickChatInList, loginInBrowser, sendMessage, shot } from "./lib/ui";

// 抓網頁（ADR-0363 PR 5）：真的後端，不連外（測試環境擋掉對外連線）。使用者寫的是這台電腦的位址：走到
// 「不是公網」就代表它通過了「這段對話出現過」那一關。

const CHAT = "讀網頁的對話";
const SEED_EPOCH_MS = 1_790_000_000_000;

test("web_fetch：使用者寫過的網址才去抓，靈魂自己拼的不抓", async ({ page }, info) => {
  const admin = await adminLogin();
  await createSoul(admin, "WebSoul", ["research"]); // 沒勾 web_fetch：跟著 research 一起有
  await createChat(admin, { id: "web-fetch-chat", title: CHAT, agentId: "WebSoul", updatedAt: SEED_EPOCH_MS });
  await loginInBrowser(page);
  await resetRecorders();
  await clickChatInList(page, CHAT);

  const toolAnswers = async () =>
    (await modelCalls()).filter((call) => !call.reviewer && call.lastRole === "tool").map((call) => call.lastText);
  await sendMessage(page, fetchRequest("http://127.0.0.1/page"));
  await expect(page.getByText(FAKE_AFTER_TOOL_REPLY)).toBeVisible();
  await sendMessage(page, fetchMadeUpRequest("secret"));
  await expect.poll(async () => (await toolAnswers()).length).toBe(2); // 捲出去的訊息不在頁面上，不數畫面上有幾則
  await expect(page.getByText(FAKE_AFTER_TOOL_REPLY).last()).toBeVisible();

  const answers = await toolAnswers();
  expect(answers[0]).toContain("127.0.0.1 is not on the public internet");
  expect(answers[1]).toContain("has not come up in this conversation");
  await shot(page, info, "answered");
});
