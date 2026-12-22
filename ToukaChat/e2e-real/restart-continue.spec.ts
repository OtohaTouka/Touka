import { expect, test } from "@playwright/test";
import { adminLogin, createChat, createSoul, createUser, disableHooks, login, savedMessages } from "./lib/api";
import { FAKE_BEFORE_TOOL_TEXT, FAKE_TEXT_REPLY } from "./lib/constants";
import {
  BACKEND_RESTART_TIMEOUT_MS, modelCalls, modelHolding, resetRecorders, restartBackend, sentRecords, turnCheckpointSteps,
} from "./lib/control";
import { clickChatInList, loginInBrowser, openSystemPanel, sendMessage, shot } from "./lib/ui";

// A2（ADR-0367）：Touka 在一輪做到一半時重開。重開後看得到半截回覆與標示、側欄「上次未完成」列著這段
// 對話；按「繼續」，伺服器寫一則提示（不算你說的話），靈魂接著做完。重開會清掉記憶體裡的狀態，
// 用自己的帳號與靈魂，串行跑。
test.describe.configure({ mode: "serial" });

const PASSWORD = "restart-continue-password-1";
const SOUL = "RestartSoul";
const CHAT = "重開後繼續";
const CHAT_ID = "restart-chat";
const REQUEST = "E2E_SEQ_RESTART:step 請先看一下檔案再回答";
const NOTICE = "Touka 重開，這一輪做到一半";

test("Touka 中途重開：看得到做到一半的那一輪，按「繼續」做完", async ({ page }, info) => {
  test.setTimeout(BACKEND_RESTART_TIMEOUT_MS + 120_000); // 重開最久的時間，加上前後的步驟
  const admin = await adminLogin();
  await disableHooks(admin);
  await createSoul(admin, SOUL);
  const email = "restart-continue@touka.io";
  await createUser(admin, email, PASSWORD, [SOUL]);
  await createChat(await login(email, PASSWORD), { id: CHAT_ID, title: CHAT, agentId: SOUL });
  await resetRecorders();
  await loginInBrowser(page, email, PASSWORD);
  await clickChatInList(page, CHAT);

  // 讀完一個檔、下一次問模型時停住：存檔點裡有那一步
  await sendMessage(page, REQUEST);
  await modelHolding(1);
  await expect.poll(() => turnCheckpointSteps(CHAT_ID).length).toBeGreaterThan(0);

  // 頁面先離開（開著的串流會讓後端關不掉），再在同一個沙盒重開；扣著的那次斷掉
  await page.goto("about:blank");
  await restartBackend();
  await resetRecorders();
  const token = await login(email, PASSWORD); // 沙盒的登入密鑰每個行程不同
  const before = await savedMessages(token, CHAT_ID);
  const cut = before.find((message) => message.interrupted === true);
  expect(cut?.role).toBe("assistant");

  await loginInBrowser(page, email, PASSWORD);
  await clickChatInList(page, CHAT);
  await expect(page.getByText(NOTICE)).toBeVisible();
  await expect(page.getByText(FAKE_BEFORE_TOOL_TEXT)).toBeVisible();
  await openSystemPanel(page);
  await expect(page.getByTestId("interrupted-runs-notice")).toContainText("網頁對話做到一半");
  await shot(page, info, "interrupted");

  await page.getByRole("button", { name: "繼續", exact: true }).click();
  await expect(page.getByText(FAKE_TEXT_REPLY)).toBeVisible();
  await expect(page.getByText("已按「繼續」")).toBeVisible();
  await expect(page.getByTitle("停止")).toHaveCount(0);

  // 送給模型的最後一則 user 是存檔裡伺服器寫的提示，前面帶著被打斷的那則；提示沒有送出紀錄
  const saved = await savedMessages(token, CHAT_ID);
  const prompt = saved.find((message) => message.origin === "continue");
  expect(prompt).toMatchObject({ role: "user", name: "System", parentId: cut?.id });
  const turns = (await modelCalls()).filter((call) => !call.reviewer);
  expect(turns.at(-1)?.turnText.startsWith(prompt?.content ?? "?")).toBe(true);
  expect(turns.at(-1)?.allText).toContain(FAKE_BEFORE_TOOL_TEXT);
  expect(sentRecords(CHAT_ID).map((record) => record.node_id)).not.toContain(prompt?.id);
  await shot(page, info, "continued");

  // 開了新的一輪：「上次未完成」不再列，被打斷那則上也沒有「繼續」
  await expect(page.getByTestId("interrupted-runs-notice")).toHaveCount(0, { timeout: 20_000 });
  await expect(page.getByRole("button", { name: "繼續", exact: true })).toHaveCount(0);
});
