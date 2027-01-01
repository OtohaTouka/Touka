import { expect, test, type Locator, type Page, type TestInfo } from "@playwright/test";
import { adminLogin, createSoul, disableHooks, latestSessionId, savedSnapshot, setSlidingWindow } from "./lib/api";
import { ALLERGY, FAKE_AFTER_TOOL_REPLY, FAKE_TEXT_REPLY } from "./lib/constants";
import { modelCalls, resetRecorders } from "./lib/control";
import type { ModelCall } from "./lib/fake_model";
import {
  clickChatInList, composer, loginInBrowser, newChatWith, openChat, openSideMenu, renameChat, sendMessage, shot,
  switchToAuto,
} from "./lib/ui";

// ADR-0402：靈魂記下的事整理成兩份短檔，放在它眼前。預設關，這裡從設定頁打開，也順便驗那個開關。
// 他說過一次過敏，之後任何一段新對話問晚餐，不用查就在系統提示裡；忘掉之後，別段對話的下一句就沒有了。
const SOUL = "NotesInViewSoul";
const DINNER = "晚餐吃什麼";
const FIRST = "說過敏的那段";
const TITLE_RULE = "眼前用的短標題"; // 打開之後，記憶工具的說明才有這一句

let token = "";

test.beforeAll(async () => {
  token = await adminLogin();
});

test.afterAll(async () => {
  await setSlidingWindow(token, { notes_in_view_enabled: false });
});

/** 系統提示裡靈魂眼前的筆記；沒有那一段是空字串。 */
const inView = (call: ModelCall) => call.systemText.match(/<own_notes>\n([\s\S]*?)\n<\/own_notes>/)?.[1] ?? "";

/** 說一句，等回覆；回傳這一輪叫模型的每一次。 */
async function say(page: Page, words: string, reply: string): Promise<ModelCall[]> {
  await resetRecorders();
  const before = await page.getByText(reply, { exact: true }).count();
  await sendMessage(page, words);
  await expect(page.getByText(reply, { exact: true })).toHaveCount(before + 1);
  await expect(composer(page)).toBeEnabled();
  return (await modelCalls()).filter((call) => call.turnText.includes(words));
}

/** ``groups``：電腦寬度要先打開「對話」那一組；手機上分頁排成一列，沒有分組。 */
async function openSlidingWindowTab(page: Page, ...groups: string[]): Promise<void> {
  await openSideMenu(page);
  await page.getByRole("menuitem", { name: "設定", exact: true }).click();
  for (const name of groups) await page.getByRole("button", { name, exact: true }).click();
  await page.getByText("滑動視窗", { exact: true }).first().click();
}

/** 換深淺色（像別的分頁改了主題），等 ``box`` 的字換好顏色：它是慢慢換過去的。 */
async function wear(page: Page, theme: string, box: Locator): Promise<void> {
  await page.evaluate((newValue) => window.dispatchEvent(new StorageEvent("storage", { key: "touka_theme_mode", newValue })), theme);
  await expect(page.locator("html")).toHaveClass(new RegExp(`(^| )${theme}( |$)`));
  await expect(box).toHaveCSS("color", await page.evaluate(() => getComputedStyle(document.body).color));
}

/** 在設定頁打開、存好；重新整理之後還開著，字數是預設的。 */
async function turnOn(page: Page, info: TestInfo): Promise<void> {
  await openSlidingWindowTab(page, "對話");
  const notes = page.getByRole("switch", { name: "把靈魂記下的事放在它眼前" });
  const chars = page.getByRole("spinbutton", { name: "兩份合計最多幾個字" });
  await expect(notes).toBeChecked({ checked: false });
  await expect(chars).toBeDisabled();
  await notes.click();
  const saved = page.waitForResponse((response) =>
    response.url().endsWith("/system/sliding_window") && response.request().method() === "POST");
  await page.getByRole("button", { name: "儲存設定" }).click();
  const sent = (await saved).request().postDataJSON();
  expect(sent).toHaveProperty("notes_in_view_enabled", true);
  expect(sent).not.toHaveProperty("notes_in_view_chars"); // 沒動過的不送，不算他選的
  await openChat(page);
  await openSlidingWindowTab(page, "對話");
  await expect(notes).toBeChecked();
  await expect(chars).toBeEnabled();
  await expect(chars).toHaveValue("4500");
  for (const theme of ["light", "dark"]) {
    await wear(page, theme, chars);
    await shot(page, info, `setting-${theme}`, notes);
  }
  await openChat(page);
}

test("打開之後：說過一次過敏，新的對話問晚餐就在眼前；忘掉之後，別段對話的下一句就沒有了", async ({ page }, info) => {
  test.setTimeout(240_000);
  await disableHooks(token);
  await createSoul(token, SOUL, ["memory_tools"]);
  await loginInBrowser(page);
  await newChatWith(page, SOUL);
  const [off] = await say(page, DINNER, FAKE_TEXT_REPLY);
  expect(off.systemText).not.toContain("own_notes");
  expect(off.tools).toContain("memory_tools");
  expect(off.toolFields).not.toContain(TITLE_RULE);
  await turnOn(page, info);

  // 對話一：他說，靈魂記。標題和「會不會過去」是照打開之後的說明填的
  await newChatWith(page, SOUL);
  await switchToAuto(page); // 記東西在 Manual 要人按
  const [asked, stored] = await say(page, `E2E_SEQ_ALLERGY_SAVE:go ${ALLERGY}`, FAKE_AFTER_TOOL_REPLY);
  expect(asked.toolFields).toContain(TITLE_RULE);
  expect(stored.lastText).toMatch(/\(ID: fact_\w+\)/);
  const first = await latestSessionId(token);
  await renameChat(page, (await savedSnapshot(token, first)).session.title, FIRST);

  // 對話二：沒有查，過敏就在「一直是這樣」底下
  await newChatWith(page, SOUL);
  const [dinner, ...more] = await say(page, DINNER, FAKE_TEXT_REPLY);
  expect(more).toEqual([]);
  expect(inView(dinner)).toMatch(new RegExp(`## 一直是這樣\\n(?:- .*\\n)*- ${ALLERGY}`));
  await shot(page, info, "dinner");

  // 在對話二叫它忘掉；回對話一再說一句：那一句不在了，只剩件數
  await switchToAuto(page);
  const forgot = await say(page, "E2E_SEQ_ALLERGY_FORGET:go 忘掉我過敏的事", FAKE_AFTER_TOOL_REPLY);
  expect(forgot.at(-1)?.lastText).toContain("收起來了");
  await clickChatInList(page, FIRST);
  await expect(page.getByText(ALLERGY)).toBeVisible();
  const [after] = await say(page, "那點心呢", FAKE_TEXT_REPLY);
  expect(inView(after)).toContain("另外收起來 1 件");
  expect(inView(after)).not.toContain("蝦子");
  await shot(page, info, "forgotten");
});

test.describe("手機", () => {
  test.use({ viewport: { width: 375, height: 812 } });

  test("手機：說明看得完、數字框按得到、不橫向捲動", async ({ page }, info) => {
    await setSlidingWindow(token, { notes_in_view_enabled: true });
    await loginInBrowser(page);
    await openSlidingWindowTab(page);
    const chars = page.getByRole("spinbutton", { name: "兩份合計最多幾個字" });
    await chars.fill("12000");
    await chars.blur();
    await expect(chars).toHaveValue("10000"); // 拉回範圍內
    for (const theme of ["dark", "light"]) {
      await wear(page, theme, chars);
      await shot(page, info, theme, chars);
    }
    expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
  });
});
