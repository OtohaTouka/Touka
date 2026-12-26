import { expect, test } from "@playwright/test";
import { adminLogin, createSoul, latestSessionId, savedMessages } from "./lib/api";
import { FAKE_AFTER_TOOL_REPLY, FAKE_TEXT_REPLY, readRequest } from "./lib/constants";
import { holdModelCall, modelCalls, modelHolding, releaseModel, resetRecorders } from "./lib/control";
import { composer, loginInBrowser, openChat, selectSoul, sendMessage, shot } from "./lib/ui";

// 上傳的檔存進要回答的靈魂的空間：先夾檔再選靈魂也一樣；它照提示的路徑讀得到，同名的不會蓋掉前一個。

const SOUL = "UploadSoul";
const NAME = "合約.md"; // 畫面與提示用原本的檔名；存下的名稱裡中文是底線

/** 超過直接放進訊息的大小，才會存成檔；要找的字在最前面。 */
function bigText(words: string, name = NAME) {
  return { name, mimeType: "text/markdown", buffer: Buffer.from(`${words}\n${"filler line\n".repeat(8000)}`) };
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
  const first = `outputs/uploads/${sessionId}/__.md`;
  const second = `outputs/uploads/${sessionId}/__-2.md`;
  const [told] = (await modelCalls()).filter((call) => !call.reviewer);
  expect(told.lastText).toContain(`[Uploaded file: ${NAME} (saved at: ${first} in your own vault)`);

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

  // 存檔記的是原本的檔名與存下的路徑，不含檔案本身
  await expect.poll(async () => (await savedMessages(admin, sessionId)).filter((one) => one.role === "user").length).toBe(3);
  const saved = JSON.stringify(await savedMessages(admin, sessionId));
  expect(saved).toContain(`"name":"${NAME}"`);
  expect(saved).toContain(`"relpath":"${second}"`);
  expect(saved).not.toContain('"file":');
});

test("存不成的檔：說原因，拿掉附件就送得出去；無痕對話當場說不收", async ({ page }, info) => {
  await loginInBrowser(page);
  await openChat(page);
  await resetRecorders();

  await page.getByRole("button", { name: "新增對話" }).click();
  await page.locator('input[type="file"]').setInputFiles(bigText("body {}", "style.scss"));
  await sendMessage(page, "看這個樣式");
  await expect(page.getByText("這種檔案目前不收")).toBeVisible();
  await expect(composer(page)).toHaveValue("看這個樣式");
  await shot(page, info, "refused");
  expect(await modelCalls()).toEqual([]);
  await page.getByRole("button", { name: "移除附件" }).click();
  await composer(page).press("Enter");
  await expect(page.getByText(FAKE_TEXT_REPLY).first()).toBeVisible();

  await page.getByRole("button", { name: "無痕對話" }).click();
  await page.locator('input[type="file"]').setInputFiles(bigText("private"));
  await expect(page.getByText("無痕對話不存檔")).toBeVisible();
  await expect(page.getByRole("button", { name: "移除附件" })).toHaveCount(0);
  await shot(page, info, "incognito");
});

test("回覆中排隊的一句帶著存不成的檔：沒送出，字回到輸入框", async ({ page }, info) => {
  await loginInBrowser(page);
  await openChat(page);
  await resetRecorders();
  await page.getByRole("button", { name: "新增對話" }).click();
  const box = page.locator("textarea"); // 回覆中的提示字和平常不一樣，所以不用提示字找

  await holdModelCall(1);
  try {
    await sendMessage(page, "先說一句");
    await modelHolding();
    await page.locator('input[type="file"]').setInputFiles(bigText("body {}", "style.scss"));
    await box.fill("看這個樣式");
    await box.press("Enter");
    await expect(page.getByLabel("排隊中的補充")).toContainText("看這個樣式");
    await expect(box).toHaveValue("");
    await shot(page, info, "queued");
  } finally {
    await releaseModel();
  }

  // 這一輪答完就自動送出那句；檔案存不成，所以沒送，字和檔都在輸入框
  await expect(page.getByText("這種檔案目前不收")).toBeVisible();
  await expect(composer(page)).toHaveValue("看這個樣式");
  await expect(page.getByRole("button", { name: "移除附件" })).toBeVisible();
  await shot(page, info, "put-back");
  expect(await modelCalls()).toHaveLength(1);

  await page.getByRole("button", { name: "移除附件" }).click();
  await composer(page).press("Enter");
  await expect.poll(async () => (await modelCalls()).map((call) => call.lastText)).toEqual(["先說一句", "看這個樣式"]);
  await expect(composer(page)).toHaveValue("");
});
