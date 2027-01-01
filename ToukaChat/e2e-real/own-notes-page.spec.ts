import { expect, test, type Locator, type Page, type TestInfo } from "@playwright/test";
import { PASSWORD } from "./lib/activity";
import { adminLogin, createSoul, createUser, disableHooks, login } from "./lib/api";
import { API_ORIGIN, FAKE_AFTER_TOOL_REPLY, LONG_REPLY_REQUEST, LONG_REPLY_TAIL, NOTE_AFTER, NOTE_BEFORE } from "./lib/constants";
import { holdModelCall, modelCalls, modelHolding, releaseModel, resetRecorders } from "./lib/control";
import { backToDesktop, loginInBrowser, newChatWith, reloadAndSettle, sendMessage, shot, switchToAuto } from "./lib/ui";

// ADR-0403：靈魂記下、改了、收起他的事，回覆下面有一行灰字，點開看得到是哪幾件、收得回來；
// 「⋯」的「它記得的事」是整頁，可以放回。別人的靈魂一律 403。
const SOUL = "NotesPageSoul";
const BUSY_SOUL = "NotesBusySoul";
const HIS = "notes-page@touka.io";
const OTHER = "notes-page-other@touka.io";
const OTHER_ADMIN = "notes-page-admin@touka.io";

const line = (page: Page) => page.getByTestId("own-notes-line");
const dialog = (page: Page, soul = SOUL) => page.getByRole("dialog", { name: `${soul} 記得的事` });
const PUT_AWAY = /^收起來的一件（.+ 記的）$/;

/** 在新的對話裡說一句，等靈魂用完工具；回傳最後一個工具結果。 */
async function say(page: Page, words: string, soul = SOUL): Promise<string> {
  await newChatWith(page, soul);
  await switchToAuto(page); // 記東西在 Manual 要人按
  await sendMessage(page, words);
  await expect(page.getByText(FAKE_AFTER_TOOL_REPLY, { exact: true })).toBeVisible();
  return (await modelCalls()).filter((call) => call.turnText.includes(words)).at(-1)?.lastText ?? "";
}

async function openFromMenu(page: Page): Promise<void> {
  await page.locator('aside [role="treeitem"][aria-current="true"]').getByRole("button", { name: /^會話選項：/ }).click();
  await page.getByRole("menuitem", { name: "它記得的事" }).click();
  await expect(dialog(page)).toBeVisible();
}

/** 深淺色各拍一張；視窗裡不能左右捲。 */
async function look(page: Page, info: TestInfo, step: string, focus?: Locator): Promise<void> {
  for (const theme of ["light", "dark"]) {
    await page.evaluate((newValue) => window.dispatchEvent(new StorageEvent("storage", { key: "touka_theme_mode", newValue })), theme);
    await expect(page.locator("html")).toHaveClass(new RegExp(`(^| )${theme}( |$)`));
    await shot(page, info, `${step}-${theme}`, focus);
  }
  const wide = await page.evaluate(() => [...document.querySelectorAll('[role="dialog"], [role="dialog"] *')]
    .filter((one) => one.scrollWidth > one.clientWidth && ["auto", "scroll"].includes(getComputedStyle(one).overflowX)).length);
  expect(wide).toBe(0);
  expect(await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)).toBeLessThanOrEqual(0);
}

test("記下的看得到、收得起來、放得回來；別人的靈魂看不到", async ({ page, request }, info) => {
  test.setTimeout(300_000);
  const admin = await adminLogin();
  await disableHooks(admin);
  await createSoul(admin, SOUL, ["memory_tools"]);
  await createUser(admin, HIS, PASSWORD, [SOUL]);
  await createUser(admin, OTHER, PASSWORD, []);
  await createUser(admin, OTHER_ADMIN, PASSWORD, [], "admin");
  await resetRecorders();
  await loginInBrowser(page, HIS, PASSWORD);

  // 說一句 → 灰字；重新整理還在
  await say(page, "E2E_SEQ_NOTE_SAVE:go 我現在晨跑都在河濱公園，一次五公里");
  await expect(line(page)).toHaveText(/^記下 1 件/);
  await reloadAndSettle(page);
  await expect(line(page)).toHaveText(/^記下 1 件/);
  await shot(page, info, "1-line", line(page));

  // 點開看到那一句，收起來：內容就不見了，焦點在那一格
  await line(page).click();
  await expect(dialog(page).getByRole("heading", { name: "這一則回覆動到的" })).toBeVisible();
  await expect(dialog(page).getByText(NOTE_BEFORE, { exact: true }).last()).toBeVisible();
  await expect(dialog(page)).toContainText("你說的");
  await look(page, info, "2-from-reply");
  await dialog(page).getByRole("button", { name: "收起來" }).click();
  await expect(dialog(page).getByRole("heading", { name: PUT_AWAY })).toBeFocused();
  await expect(dialog(page)).not.toContainText("河濱公園");
  await page.keyboard.press("Escape");
  await expect(line(page)).toBeFocused();
  expect(await say(page, "E2E_SEQ_NOTE_FIND:go 你還記得我晨跑嗎")).not.toContain("河濱公園");
  await expect(line(page)).toHaveCount(0); // 只有查，沒有動到

  // 「⋯」打開整頁，用鍵盤放回 → 新的對話又找得到
  await openFromMenu(page);
  await expect(dialog(page).getByRole("heading", { name: "收起來的（1 件）" })).toBeVisible();
  await expect(dialog(page)).not.toContainText("河濱公園");
  await dialog(page).getByRole("button", { name: "看內容" }).click();
  await expect(dialog(page).getByText(NOTE_BEFORE, { exact: true })).toBeVisible();
  await look(page, info, "3-page");
  await dialog(page).getByRole("button", { name: "放回" }).focus();
  await page.keyboard.press("Enter");
  await expect(dialog(page).getByRole("heading", { name: "全部的事（1 件）" })).toBeVisible();
  await expect(dialog(page).getByRole("heading", { level: 4 })).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(page.locator("aside [role=treeitem]:focus")).toHaveCount(1);
  expect(await say(page, "E2E_SEQ_NOTE_FIND:go 我平常在哪裡晨跑")).toContain(NOTE_BEFORE);

  // 改過一次 → 兩句都在，舊的寫「後來改了」；手機寬度也好按
  await say(page, "E2E_SEQ_NOTE_CHANGE:go 我晨跑改到學校操場了，一次三公里");
  await expect(line(page)).toHaveText(/^更動 1 件/);
  await page.setViewportSize({ width: 375, height: 812 });
  await expect(page.getByRole("dialog")).toBeVisible(); // 對話清單的抽屜
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await line(page).click();
  await expect(dialog(page).getByText(NOTE_AFTER, { exact: true }).last()).toBeVisible();
  await expect(dialog(page).getByText(NOTE_BEFORE, { exact: true })).toBeVisible();
  await expect(dialog(page)).toContainText("後來改了");
  await dialog(page).getByRole("button", { name: "看它記得的全部" }).click();
  await dialog(page).getByRole("button", { name: "現在放在它眼前的" }).click();
  for (const button of await dialog(page).getByRole("button").all()) {
    expect((await button.boundingBox())?.height).toBeGreaterThanOrEqual(40);
  }
  await look(page, info, "4-phone");
  await page.keyboard.press("Escape");
  await backToDesktop(page);

  // 別人的靈魂、不是主人的管理員：同一個 403，和沒有的靈魂一字不差
  const ask = async (email: string, soul: string) => {
    const authorization = `Bearer ${await login(email, PASSWORD)}`;
    const answer = await request.get(`${API_ORIGIN}/v1/ui/soul-notes/${soul}`, { headers: { authorization } });
    return { status: answer.status(), body: await answer.text() };
  };
  const denied = await ask(OTHER, SOUL);
  expect(denied.status).toBe(403);
  expect(await ask(OTHER, "NoSuchSoul")).toEqual(denied);
  expect(await ask(OTHER_ADMIN, SOUL)).toEqual(denied);
  expect((await ask(HIS, SOUL)).status).toBe(200);
});

test("等下一則回覆時點開灰字：新的回覆把那一行推出畫面，視窗還在、還按得到", async ({ page }, info) => {
  const admin = await adminLogin();
  await disableHooks(admin);
  await createSoul(admin, BUSY_SOUL, ["memory_tools"]);
  await resetRecorders();
  await loginInBrowser(page);
  await say(page, "E2E_SEQ_NOTE_SAVE:go 我現在晨跑都在河濱公園，一次五公里", BUSY_SOUL);

  await holdModelCall(1);
  await sendMessage(page, `${LONG_REPLY_REQUEST} 說說河濱公園`);
  await modelHolding();
  await line(page).click();
  const open = dialog(page, BUSY_SOUL);
  await expect(open.getByRole("button", { name: "收起來" })).toBeVisible();
  await releaseModel();
  await expect(page.getByText(LONG_REPLY_TAIL)).toBeInViewport();
  await expect(line(page)).toHaveCount(0); // 清單只留畫面上的幾則
  await open.getByRole("button", { name: "收起來" }).click();
  await expect(open.getByRole("heading", { name: PUT_AWAY })).toBeFocused();
  await shot(page, info, "still-open");
  await page.keyboard.press("Escape");
  await expect(open).toHaveCount(0);
  await expect(page.locator("main [data-virtuoso-scroller]")).toBeFocused(); // 那一行不在了，交給訊息清單
});
