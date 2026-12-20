import { expect, test } from "@playwright/test";
import { adminLogin, createChat, createSoul } from "./lib/api";
import { FAKE_AFTER_TOOL_REPLY, fetchMadeUpRequest, fetchRequest } from "./lib/constants";
import { modelCalls, resetRecorders } from "./lib/control";
import { clickChatInList, loginInBrowser, sendMessage, shot } from "./lib/ui";

// 抓網頁（ADR-0363 PR 5）：真的後端，不連外。`.invalid` 是保留的網域，一定查不到，所以走到「查不到」
// 就代表網址通過了「這段對話出現過」那一關。

const CHAT = "讀網頁的對話";
const SEED_EPOCH_MS = 1_790_000_000_000;

test("web_fetch：使用者寫過的網址才去抓，靈魂自己拼的不抓", async ({ page }, info) => {
  const admin = await adminLogin();
  await createSoul(admin, "WebSoul", ["research"]); // 沒勾 web_fetch：跟著 research 一起有
  await createChat(admin, { id: "web-fetch-chat", title: CHAT, agentId: "WebSoul", updatedAt: SEED_EPOCH_MS });
  await loginInBrowser(page);
  await resetRecorders();
  await clickChatInList(page, CHAT);

  await sendMessage(page, fetchRequest("https://touka-e2e.invalid/page"));
  await expect(page.getByText(FAKE_AFTER_TOOL_REPLY)).toHaveCount(1);
  await sendMessage(page, fetchMadeUpRequest("secret"));
  await expect(page.getByText(FAKE_AFTER_TOOL_REPLY)).toHaveCount(2);

  const answers = (await modelCalls()).filter((call) => !call.reviewer && call.lastRole === "tool").map((call) => call.lastText);
  expect(answers).toHaveLength(2);
  expect(answers[0]).toContain("touka-e2e.invalid could not be found");
  expect(answers[1]).toContain("has not come up in this conversation");
  await shot(page, info, "answered");
});
