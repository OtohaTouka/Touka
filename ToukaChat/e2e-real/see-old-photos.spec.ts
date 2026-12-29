import { expect, test, type Locator, type Page, type TestInfo } from "@playwright/test";
import { deleteChatInList, pulseTitle } from "./lib/activity";
import { adminLogin, awakenSoulOf, createChat, createSoul, disableHooks, savedMessages, sessionIdByTitle } from "./lib/api";
import { FAKE_AFTER_TOOL_REPLY, FAKE_TEXT_REPLY, FAKE_VISION_MODEL_ID, OLD_PHOTO_WORDS } from "./lib/constants";
import { modelCalls, resetRecorders } from "./lib/control";
import { pngUrl } from "./lib/history";
import { clickChatInList, loginInBrowser, newChatWith, reloadAndSettle, sendMessage, shot } from "./lib/ui";

// ADR-0277（2026-12-29 照片修訂）：他在網頁上時，靈魂可以把以前的照片再拿出來看一次；回覆裡留一行，
// 寫是哪一天、哪段對話，點開就是那張。他不在的時候只有文字。

const SOUL = "PhotoSoul";
const OLD_CHAT = "see-old-photos-chat";
const OLD_TITLE = "去年夏天在海邊的那個下午，還有後來一起整理照片時聊到的事";
const SEED_EPOCH_MS = 1_790_000_000_000;
const COLOR: [number, number, number] = [222, 170, 120];
const SHELL = pngUrl(480, 320, COLOR);
const ASK = "E2E_SEQ_SEE_OLD_PHOTO:go 你還記得我給你看過的那個嗎";
const ALONE = "E2E_SEQ_SEE_OLD_PHOTO:go 自己醒來時想到的";
const LINE = new RegExp(`看了一張以前的照片：\\d{4}-\\d\\d-\\d\\d \\d\\d:\\d\\d，對話「${OLD_TITLE}」`);

const line = (page: Page): Locator => page.getByTestId("tool-group-row").getByRole("button", { name: LINE });
const photo = (page: Page): Locator => page.getByRole("img", { name: "靈魂拿出來看的那張照片" });

/** 他傳一張照片、說一句話，等回覆寫完、都存好。 */
async function sendShell(page: Page, admin: string, words: string, find: () => Promise<string>): Promise<void> {
  await page.locator('input[type="file"]').setInputFiles({
    name: "shell.png", mimeType: "image/png", buffer: Buffer.from(SHELL.split(",")[1], "base64"),
  });
  await expect(page.getByAltText("preview")).toBeVisible();
  await sendMessage(page, words);
  await expect(page.getByText(FAKE_TEXT_REPLY)).toBeVisible();
  // 回覆出現時，網頁可能還沒把這段對話存好：連「找對話」也一起重試
  await expect(async () => {
    const saved = await savedMessages(admin, await find());
    expect(JSON.stringify(saved)).toContain(SHELL);
    expect(saved).toHaveLength(2);
  }).toPass({ timeout: 30_000 });
}

/** 工具收成一行，那一行照樣看得到；點開是他當時傳的那張。 */
async function openPhoto(page: Page): Promise<void> {
  await expect(line(page)).toBeVisible();
  await expect(page.getByTestId("tool-group-row").getByRole("button").first()).toHaveAttribute("aria-expanded", "false");
  await expect(photo(page)).toHaveCount(0);
  const sent = page.waitForResponse((response) => response.url().includes("/photos/"));
  await line(page).click();
  const response = await sent;
  expect(response.headers()["content-type"]).toBe("image/png");
  expect(response.headers()["cache-control"]).toBe("no-store");
  await expect.poll(() => photo(page).evaluate((img: HTMLImageElement) => img.complete && img.naturalWidth)).toBe(480);
  expect(await photo(page).evaluate((img: HTMLImageElement) => {
    const canvas = Object.assign(document.createElement("canvas"), { width: 1, height: 1 });
    const pen = canvas.getContext("2d");
    pen?.drawImage(img, 0, 0);
    return [...(pen?.getImageData(0, 0, 1, 1).data ?? [])].slice(0, 3);
  })).toEqual(COLOR);
}

/** 淺色、深色、手機 375 寬各一張；很長的對話名稱要換行，不能切掉或撐開版面。 */
async function lookAt(page: Page, info: TestInfo): Promise<void> {
  for (const theme of ["light", "dark"]) {
    await page.evaluate((newValue) => window.dispatchEvent(new StorageEvent("storage", { key: "touka_theme_mode", newValue })), theme);
    await expect(page.locator("html")).toHaveClass(new RegExp(`(^| )${theme}( |$)`));
    await shot(page, info, theme, photo(page));
  }
  await page.setViewportSize({ width: 375, height: 812 });
  await expect(page.getByRole("dialog")).toBeVisible(); // 對話清單的抽屜
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(line(page)).toBeVisible();
  const words = await line(page).getByText(LINE).last().boundingBox();
  expect(words && words.x >= 0 && words.x + words.width <= 375 && words.height > 30).toBe(true); // 換成好幾行
  await shot(page, info, "phone-375-folded");
  if ((await photo(page).count()) === 0) await line(page).click(); // 換版面會重新掛上、又收起來
  await expect(photo(page)).toBeVisible();
  expect(await page.evaluate(() => [document.documentElement, ...document.querySelectorAll("[data-virtuoso-scroller]")]
    .filter((element) => element.scrollWidth > element.clientWidth + 1).length)).toBe(0);
  await shot(page, info, "phone-375", photo(page));
  await page.setViewportSize({ width: 1280, height: 720 });
}

test("靈魂把以前的照片再拿出來看：留一行、點開就是那張，他不在的時候只有文字", async ({ page }, info) => {
  const admin = await adminLogin();
  await disableHooks(admin);
  await createSoul(admin, SOUL, ["memory_tools"], FAKE_VISION_MODEL_ID);
  await createChat(admin, { id: OLD_CHAT, title: OLD_TITLE, agentId: SOUL, updatedAt: SEED_EPOCH_MS });
  await loginInBrowser(page);
  await clickChatInList(page, OLD_TITLE);
  await sendShell(page, admin, OLD_PHOTO_WORDS, async () => OLD_CHAT);

  // 他在：查到那一則、再看照片。照片在下一次請求裡，工具結果、畫面的文字都只有一句話
  await resetRecorders();
  await newChatWith(page, SOUL);
  await sendMessage(page, ASK);
  await expect(page.getByText(FAKE_TEXT_REPLY)).toBeVisible();
  await expect(page.getByTitle("停止", { exact: true })).toHaveCount(0);
  const asked = await modelCalls();
  expect(asked.map((call) => call.allText.includes(SHELL))).toEqual([false, false, true]);
  expect(asked[1].lastText).toContain("附了一張照片，message_ref=");
  expect(asked[2].allText).toContain("You can see it during this reply only");
  await openPhoto(page);
  await expect(page.locator("body")).not.toContainText(SHELL.split(",")[1].slice(0, 200));
  await lookAt(page, info);

  await reloadAndSettle(page);
  await openPhoto(page);

  // 他不在：自己醒來的那一輪拿不到照片，文字照樣查得到；畫面上沒有那一行
  await resetRecorders();
  await awakenSoulOf(SOUL, { initPrompt: ALONE });
  await expect.poll(async () => (await modelCalls()).length).toBe(3);
  const alone = await modelCalls();
  expect(alone.some((call) => call.allText.includes(SHELL.slice(0, 200)))).toBe(false);
  expect(alone[1].lastText).toContain(OLD_PHOTO_WORDS);
  expect(alone[2].lastText).toContain("old_photo_needs_the_user_here");
  await clickChatInList(page, pulseTitle(SOUL));
  await expect(page.getByText(FAKE_AFTER_TOOL_REPLY)).toBeVisible();
  await expect(page.getByText(/看以前的照片/)).toBeVisible(); // 沒看成的那一步：寫在失敗的工具裡
  await expect(page.getByText(/看了一張以前的照片/)).toHaveCount(0);
  await shot(page, info, "alone");
});

test("對話名稱是兩行的也寫得出哪一天、哪段對話；那段刪掉之後，照片說讀不到", async ({ page }, info) => {
  const admin = await adminLogin();
  await disableHooks(admin);
  await createSoul(admin, "GonePhotoSoul", ["memory_tools"], FAKE_VISION_MODEL_ID);
  await loginInBrowser(page);
  await newChatWith(page, "GonePhotoSoul");
  // 名稱自動取第一句的開頭，換行照留：這是平常就會有的名稱
  const twoLines = `你看\n${OLD_PHOTO_WORDS}`;
  const named = `你看 ${OLD_PHOTO_WORDS}`;
  await sendShell(page, admin, twoLines, () => sessionIdByTitle(admin, twoLines));

  await newChatWith(page, "GonePhotoSoul");
  await sendMessage(page, ASK);
  await expect(page.getByText(FAKE_TEXT_REPLY)).toBeVisible();
  const kept = page.getByTestId("tool-group-row")
    .getByRole("button", { name: new RegExp(`看了一張以前的照片：\\d{4}-\\d\\d-\\d\\d \\d\\d:\\d\\d，對話「${named}」`) });
  await expect(kept).toBeVisible();
  await kept.click();
  await expect(photo(page)).toBeVisible();
  await shot(page, info, "two-line-title", photo(page));
  await kept.click();

  await deleteChatInList(page, named);
  await expect(page.getByRole("button", { name: `會話選項：${named}` })).toHaveCount(0);
  await kept.click();
  await expect(page.getByText("這張照片現在讀不到。")).toBeVisible();
  await expect(photo(page)).toHaveCount(0);
  await shot(page, info, "gone", page.getByText("這張照片現在讀不到。"));
});
