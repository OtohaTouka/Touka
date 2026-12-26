import { expect, test } from "@playwright/test";
import { adminLogin, createSoul, latestSessionId, savedMessages } from "./lib/api";
import { FAKE_AFTER_TOOL_REPLY, FAKE_TEXT_REPLY, readRequest } from "./lib/constants";
import { modelCalls, resetRecorders } from "./lib/control";
import { loginInBrowser, openChat, selectSoul, sendMessage, shot } from "./lib/ui";

// 上傳的檔存進要回答的靈魂的空間：先夾檔再選靈魂也一樣；它照提示的路徑讀得到，同名的不會蓋掉前一個。

const SOUL = "UploadSoul";
const NAME = "notes.md";

/** 超過直接放進訊息的大小，才會存成檔；要找的字在最前面。 */
function bigText(words: string) {
  return { name: NAME, mimeType: "text/markdown", buffer: Buffer.from(`${words}\n${"filler line\n".repeat(8000)}`) };
}

test("上傳的檔：靈魂照提示的路徑讀得到，同名第二個不蓋掉第一個", async ({ page }, info) => {
  const admin = await adminLogin();
  await createSoul(admin, SOUL, ["read"]);
  await loginInBrowser(page);
  await openChat(page);
  await resetRecorders();

  // 新對話、還是一般模型時就夾檔，之後才選靈魂
  await page.getByRole("button", { name: "新增對話" }).click();
  await page.locator('input[type="file"]').setInputFiles(bigText("E2E-FIRST-FILE"));
  await expect(page.getByText(NAME)).toBeVisible();
  await selectSoul(page, SOUL);
  await shot(page, info, "picked");
  await sendMessage(page, "先收著");
  await expect(page.getByText(FAKE_TEXT_REPLY).first()).toBeVisible();

  const sessionId = await latestSessionId(admin);
  const first = `outputs/uploads/${sessionId}/notes.md`;
  const second = `outputs/uploads/${sessionId}/notes-2.md`;
  const [told] = (await modelCalls()).filter((call) => !call.reviewer);
  expect(told.lastText).toContain(`saved at: ${first} in your own vault`);

  // 同名再傳一個：提示的是新名稱，讀到的是第二個檔
  await page.locator('input[type="file"]').setInputFiles(bigText("E2E-SECOND-FILE"));
  await sendMessage(page, readRequest(second));
  await expect(page.getByText(FAKE_AFTER_TOOL_REPLY).first()).toBeVisible();
  await shot(page, info, "second-read");
  // 第一個還在，內容沒變
  await sendMessage(page, readRequest(first));
  await expect.poll(async () => (await modelCalls()).filter((call) => call.lastRole === "tool").length).toBe(2);

  const calls = (await modelCalls()).filter((call) => !call.reviewer);
  expect(calls.find((call) => call.lastText.includes(readRequest(second)))?.lastText).toContain(`saved at: ${second} in`);
  const [readSecond, readFirst] = calls.filter((call) => call.lastRole === "tool").map((call) => call.lastText);
  expect(readSecond).toContain("E2E-SECOND-FILE");
  expect(readFirst).toContain("E2E-FIRST-FILE");

  // 存檔記的是檔名與路徑，不含檔案本身
  await expect.poll(async () => (await savedMessages(admin, sessionId)).filter((one) => one.role === "user").length).toBe(3);
  const saved = JSON.stringify(await savedMessages(admin, sessionId));
  expect(saved).toContain(`"relpath":"${second}"`);
  expect(saved).not.toContain('"file":');
});
