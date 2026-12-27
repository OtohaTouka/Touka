import { expect, test, type Page, type TestInfo } from "@playwright/test";
import { adminLogin, changeSoul, createChat, createSoul, savedSnapshot, setSlidingWindow } from "./lib/api";
import { FAKE_TEXT_REPLY } from "./lib/constants";
import { modelCalls, resetRecorders } from "./lib/control";
import { clickChatInList, composer, loginInBrowser, newChatWith, openChat, openSideMenu, sendMessage, shot } from "./lib/ui";

// 讓以前的對話重新想得起來（ADR-0277）：中途換過靈魂的對話，現在的靈魂原本想不起來；
// 在設定頁打開之後，送出去的請求裡就有那一則。開著那段對話的分頁照樣存得進去。
const BEFORE = "ClosedTalksOld";
const SOUL = "ClosedTalksSoul";
const TALK = "過敏的事";
const SAID = "我對蝦子過敏，吃了會喘不過氣";
const DINNER = "晚餐想煮蝦子義大利麵";
const CHAT_ID = "closed-talks-1";

let token = "";

/** 一問一答的對話，中途換過靈魂；``above`` 指到不存在的一則時，這段存檔就讀不了。 */
async function changedMidway(id: string, title: string, content: string, above: string | null = null): Promise<void> {
  const said = { id: "u1", role: "user", content, parentId: above, childrenIds: ["a1"], createdAt: 1_785_000_000_000 };
  const reply = { id: "a1", role: "assistant", content: "記住了", parentId: "u1", childrenIds: [], createdAt: 1_785_000_001_000 };
  await createChat(token, { id, title, agentId: BEFORE, updatedAt: 1_785_000_001_000, messages: { messages: { u1: said, a1: reply }, currentId: "a1" } });
  await changeSoul(token, id, SOUL);
}

test.beforeAll(async () => {
  token = await adminLogin();
  await createSoul(token, BEFORE);
  await createSoul(token, SOUL);
  await setSlidingWindow(token, { recall_enabled: true });
});

test.beforeEach(async () => {
  await resetRecorders();
});

test.afterAll(async () => {
  await setSlidingWindow(token, { recall_enabled: false });
});

/** 在新的一段對話說一句，等回覆存好；回傳送給模型的最後一則。 */
async function sayInNewChat(page: Page, text: string): Promise<string> {
  await resetRecorders();
  await newChatWith(page, SOUL);
  await sendMessage(page, text);
  await expect(page.getByText(FAKE_TEXT_REPLY)).toBeVisible();
  const sent = (await modelCalls()).filter((call) => call.lastText.includes(text));
  expect(sent).toHaveLength(1);
  await expect(composer(page)).toBeEnabled();
  return sent[0].lastText;
}

async function openGeneralSettings(page: Page): Promise<void> {
  await openSideMenu(page);
  await page.getByRole("menuitem", { name: "設定", exact: true }).click();
  await page.getByRole("tab", { name: "一般設定", exact: true }).click();
}

const card = (page: Page) => page.locator("section").filter({ has: page.getByRole("heading", { name: "想不起來的舊對話" }) });

/** 按「讓靈魂想得起來」，在提示框按確認。 */
async function openPicked(page: Page, count: number): Promise<void> {
  await card(page).getByRole("button", { name: `讓靈魂想得起來（${count} 段）` }).click();
  await page.getByRole("button", { name: "確認", exact: true }).click();
  await expect(page.getByText(`打開了 ${count} 段`)).toBeVisible();
}

/** 淺色、深色、手機 375 寬各一張，手機上不能撐出橫向捲軸。換寬度整頁會重新掛上，勾好的要用 ``pick`` 再勾一次。 */
async function lookAt(page: Page, info: TestInfo, step: string, pick = async () => {}): Promise<void> {
  await pick();
  for (const theme of ["light", "dark"]) {
    await page.evaluate((newValue) => window.dispatchEvent(new StorageEvent("storage", { key: "touka_theme_mode", newValue })), theme);
    await expect(page.locator("html")).toHaveClass(new RegExp(`(^| )${theme}( |$)`));
    await shot(page, info, `${step}-${theme}`, card(page));
  }
  await page.setViewportSize({ width: 375, height: 812 });
  await expect(page.getByRole("dialog")).toBeVisible(); // 對話清單的抽屜
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await pick();
  const tooWide = await card(page).evaluate((section) =>
    [document.documentElement, section, ...section.querySelectorAll("*")].filter((one) =>
      one.scrollWidth > one.clientWidth + 1 && !one.classList.contains("truncate") && getComputedStyle(one).display !== "inline").length);
  expect(tooWide).toBe(0);
  await shot(page, info, `${step}-dark-phone-375`, card(page));
  // 等手機那張卡片真的拿掉再勾：勾在舊的那張上，換上來的就是沒勾的
  await card(page).evaluate((section) => section.setAttribute("data-phone", ""));
  await page.setViewportSize({ width: 1280, height: 720 });
  await expect(page.locator("[data-phone]")).toHaveCount(0);
  await pick();
}

test("換過靈魂的對話：打開前想不起來，設定頁打開之後想得起來，開著的那段還能繼續說", async ({ page }, info) => {
  test.setTimeout(240_000);
  await changedMidway(CHAT_ID, TALK, SAID);
  await loginInBrowser(page);
  expect(await sayInNewChat(page, DINNER)).not.toContain(SAID);
  await clickChatInList(page, TALK);
  await expect(page.getByText(SAID)).toBeVisible();

  await openGeneralSettings(page);
  await lookAt(page, info, "one", () => card(page).getByRole("checkbox", { name: TALK }).check());
  await openPicked(page, 1);
  await expect(card(page).getByText(TALK, { exact: true })).toHaveCount(0);
  await openChat(page);

  // 索引在背景跟上：想不起來就換一段新對話再問，最多三次
  let shown = "";
  for (let left = 3; left > 0 && !shown.includes(SAID); left -= 1) shown = await sayInNewChat(page, DINNER);
  expect(shown).toContain(SAID);

  // 打開之前就有的那段：再說一句，照樣存得進去
  await clickChatInList(page, TALK);
  await sendMessage(page, "花生也要避開");
  await expect(page.getByText(FAKE_TEXT_REPLY)).toBeVisible();
  await expect.poll(async () => JSON.stringify((await savedSnapshot(token, CHAT_ID)).session)).toContain("花生也要避開");
});

test("很多段：清單自己捲、全選一次打開；只剩讀不了的只說一句，沒有按鈕", async ({ page }, info) => {
  test.setTimeout(240_000);
  await changedMidway("closed-talks-long", "名稱很長的一段：上個月去花蓮三天兩夜的行程、住宿、要帶的東西和每個人的分工", "早安");
  for (let n = 1; n < 12; n += 1) await changedMidway(`closed-talks-many-${n}`, `以前的對話 ${n}`, "早安");
  await changedMidway("closed-talks-broken", "讀不了的", "早安", "gone");
  await loginInBrowser(page);
  await openGeneralSettings(page);
  const boxes = card(page).getByRole("checkbox");
  await expect(card(page).getByText("以前的對話 11", { exact: true })).toBeVisible();
  await expect(card(page).getByText("讀不了的", { exact: true })).toHaveCount(0);
  await expect(card(page).getByRole("checkbox", { checked: true })).toHaveCount(0);
  await lookAt(page, info, "many", () => card(page).getByRole("button", { name: "全選對話", exact: true }).click());
  await openPicked(page, await boxes.count());
  await expect(boxes).toHaveCount(0);
  await expect(card(page).getByRole("button")).toHaveCount(0);
  await expect(card(page).getByText(/^有 \d+ 段不能打開/)).toBeVisible();
  await lookAt(page, info, "left-out");
});
