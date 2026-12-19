import { expect, test, type Locator, type Page } from "@playwright/test";
import { adminLogin, createChat, createSoul, createUser, disableHooks, latestSessionId, login, savedMessages } from "./lib/api";
import { FAKE_TEXT_REPLY } from "./lib/constants";
import { modelCalls, resetRecorders, sentRecords } from "./lib/control";
import { clickChatInList, composer, expectNoSaveNotice, loginInBrowser, reloadAndSettle, sendMessage, shot } from "./lib/ui";

// ADR-0357：從輸入框送出的那則由伺服器記下是你說的；重新產生沿用原本那則，改 AI 的回覆是就地改。
// 用自己的帳號與靈魂：清單上只有這一段對話。
const PASSWORD = "regenerate-edit-password-1";
const SOUL = "RegenSoul";
const CHAT = "重新產生與編輯";
const FIRST = "第一句話";
const EDITED_REPLY = "改過的回覆：請用藍色。";

const message = (page: Page, text: string): Locator => page.locator(".group\\/msg").filter({ hasText: text });

async function settled(page: Page, replies: number): Promise<void> {
  await expect(page.getByText(FAKE_TEXT_REPLY)).toHaveCount(replies);
  await expect(page.getByTitle("停止")).toHaveCount(0);
  await page.waitForLoadState("networkidle");
  await expectNoSaveNotice(page);
}

test("送出、重新產生、改自己的話、改 AI 的回覆", async ({ page }, info) => {
  const admin = await adminLogin();
  await disableHooks(admin);
  await createSoul(admin, SOUL);
  const email = "regenerate-edit@touka.io";
  await createUser(admin, email, PASSWORD, [SOUL]);
  const token = await login(email, PASSWORD);
  await createChat(token, { id: "regen-chat", title: CHAT, agentId: SOUL });
  await resetRecorders();
  await loginInBrowser(page, email, PASSWORD);
  await clickChatInList(page, CHAT);

  await sendMessage(page, FIRST);
  await settled(page, 1);
  const id = await latestSessionId(token);
  const [typed] = sentRecords(id);
  expect(typed).toMatchObject({ kind: "typed", edit_root_node_id: typed.node_id });

  // 重新產生：你的那則不重複，新舊回覆並列，也沒有多一筆送出紀錄
  await message(page, FAKE_TEXT_REPLY).hover();
  await page.getByTitle("重新產生").click();
  await expect(page.getByText("2/2", { exact: true })).toBeVisible();
  await settled(page, 1);
  await expect(page.getByText(FIRST, { exact: true })).toHaveCount(1);
  expect((await savedMessages(token, id)).map((node) => node.role).sort()).toEqual(["assistant", "assistant", "user"]);
  expect(sentRecords(id)).toHaveLength(1);
  await shot(page, info, "regenerated");

  // 刪掉新回覆：回到舊回覆；後面的下一則接在它後面（最後核對送給模型的內容）
  await message(page, FAKE_TEXT_REPLY).hover();
  await page.getByTitle("刪除此訊息及其後續").click();
  await expect(page.getByText("2/2", { exact: true })).toHaveCount(0);
  await settled(page, 1);
  expect(await savedMessages(token, id)).toHaveLength(2);

  // 改 AI 的回覆：不送出、編輯框關掉、重新整理後還在
  const before = (await modelCalls()).length;
  await message(page, FAKE_TEXT_REPLY).hover();
  await message(page, FAKE_TEXT_REPLY).getByTitle("編輯").click();
  await page.locator("textarea").first().fill(EDITED_REPLY);
  await page.getByRole("button", { name: "儲存修改" }).click();
  await expect(page.getByText(EDITED_REPLY)).toBeVisible();
  await expect(page.getByRole("button", { name: "儲存修改" })).toHaveCount(0);
  await reloadAndSettle(page);
  await expect(page.getByText(EDITED_REPLY)).toBeVisible();
  expect((await modelCalls()).length).toBe(before);
  await shot(page, info, "reply-edited");

  // 下一則照改過的內容送給模型
  await sendMessage(page, "第二句話");
  await settled(page, 1);
  const [call] = (await modelCalls()).slice(-1);
  expect(call.lastText).toContain("第二句話");
  expect(call.allText).toContain(EDITED_REPLY);
  expect(sentRecords(id).map((record) => record.kind)).toEqual(["typed", "typed"]);

  // 改自己的話再送：新的分支，記成改了哪一則
  await message(page, "第二句話").hover();
  await message(page, "第二句話").getByTitle("編輯").click();
  await page.locator("textarea").first().fill("第二句話，改過");
  await page.getByRole("button", { name: "儲存並重送" }).click();
  await expect(page.getByText("第二句話，改過", { exact: true })).toBeVisible();
  await settled(page, 1);
  const records = sentRecords(id);
  expect(records.map((record) => record.kind)).toEqual(["typed", "typed", "edited"]);
  expect(records[2].edit_root_node_id).toBe(records[1].node_id);
  await expect(composer(page)).toHaveValue("");
  await shot(page, info, "own-message-edited");
});
