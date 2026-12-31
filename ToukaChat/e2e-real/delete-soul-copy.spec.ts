import { randomBytes } from "node:crypto";
import { expect, test, type Page, type TestInfo } from "@playwright/test";
import { deleteChatInList, newSoulAccount, PASSWORD, row, seedChats } from "./lib/activity";
import { adminLogin, awakenSoulOf, disableHooks, savedMessages, setChatHome, setSlidingWindow, waitForFinished } from "./lib/api";
import { ASK_QUESTION, askRequest, FAKE_AFTER_TOOL_REPLY, FAKE_MODEL_ID, FAKE_TEXT_REPLY } from "./lib/constants";
import { archivedMessages, archivedUnder, carriedSummaries, modelCalls, resetRecorders } from "./lib/control";
import { longHistory } from "./lib/history";
import { clickChatInList, loginInBrowser, sendMessage, shot, splitFromSidebar } from "./lib/ui";

// 刪除對話時，靈魂那裡另外有一份才問：以前的家、切分搬走的。要一起刪，先刪靈魂那份再刪對話；
// 沒有第二份的照舊點兩下。
const MINE = "只刪我這邊的";
const BOTH = "連靈魂那份也刪";

test.afterAll(async () => {
  await setSlidingWindow(await adminLogin(), {}); // 沒帶的回預設
});

const dialog = (page: Page, title: string) => page.getByRole("dialog", { name: `刪除「${title}」？` });

/** 清單上這段的選單按「刪除對話」，等視窗出來。 */
async function askToDelete(page: Page, title: string) {
  await page.getByRole("button", { name: `會話選項：${title}` }).click();
  await page.getByRole("menuitem", { name: "刪除對話" }).click();
  await expect(dialog(page, title)).toBeVisible();
  await expect(page.getByRole("menu")).toHaveCount(0);
  await expect(dialog(page, title).getByRole("button", { name: "取消" })).toBeFocused();
  return dialog(page, title);
}

async function lookAt(page: Page, info: TestInfo, step: string): Promise<void> {
  for (const theme of ["light", "dark"]) {
    await page.evaluate((newValue) => window.dispatchEvent(new StorageEvent("storage", { key: "touka_theme_mode", newValue })), theme);
    await expect(page.locator("html")).toHaveClass(new RegExp(`(^| )${theme}( |$)`));
    await shot(page, info, `${step}-${theme}`);
  }
}

/** 視窗關了、那一列不見了。 */
async function expectGone(page: Page, title: string): Promise<void> {
  await expect(dialog(page, title)).toHaveCount(0);
  await expect(row(page, new RegExp(title))).toHaveCount(0);
}

/** 選單和視窗接著開關之後，body 不能卡在 pointer-events: none，不然整頁點不動。 */
const expectClickable = (page: Page) => expect(page.locator("body")).not.toHaveCSS("pointer-events", "none");

/** 送一則，等回覆存好。 */
async function say(page: Page, token: string, chat: string, text: string): Promise<void> {
  const replies = async () => (await savedMessages(token, chat)).filter((one) => one.content === FAKE_TEXT_REPLY).length;
  const before = await replies();
  await sendMessage(page, text);
  await expect.poll(replies).toBe(before + 1);
  await page.waitForLoadState("networkidle");
}

/** 舊對話庫裡放在這段對話底下的（含沒走的版本）有幾則。 */
const archivedFrom = (soul: string, chat: string) =>
  Object.values(archivedUnder(soul)).filter((under) => under === chat || under === `${chat}~branches`).length;

test("以前的家：問了才刪；取消什麼都不動，只刪我這邊的靈魂還留著，連它那份也刪就都沒了", async ({ page }, info) => {
  test.setTimeout(300_000);
  await resetRecorders();
  const admin = await adminLogin();
  await setSlidingWindow(admin, { summary_model: FAKE_MODEL_ID });
  await disableHooks(admin);
  const soul = "DropCopyHome";
  const { email, token } = await newSoulAccount(admin, "drop-copy-home", [soul]);
  const homes = [["drop-spring", "看櫻花那年"], ["drop-summer", "去海邊那年"], ["drop-autumn", "賞楓那年"]];
  await seedChats(token, homes.map(([id, title], i) => ({ id, title, agentId: soul, updatedAt: 10 + i })));
  await loginInBrowser(page, email, PASSWORD);

  // 一段一段當家、當家時都聊過：換下來的就是以前的家，靈魂留了整段原文和一份摘要
  for (const [id, title] of homes) {
    await setChatHome(token, id, soul);
    await page.reload();
    await row(page, `${soul}，家對話：${title}`).getByText(soul).click();
    await say(page, token, id, `${title}說的話`);
  }
  // 整理以前的家在新家聊完一輪之後跑；那時舊的還在收尾就等下一輪
  const both = ["drop-spring", "drop-summer"];
  await expect(async () => {
    if (carriedSummaries(soul).length < both.length) await say(page, token, "drop-autumn", "再說一句");
    await expect.poll(() => carriedSummaries(soul), { timeout: 10_000 }).toEqual(both);
  }).toPass({ timeout: 90_000 });
  const [spring, summer] = [archivedFrom(soul, "drop-spring"), archivedFrom(soul, "drop-summer")];
  expect(spring).toBeGreaterThanOrEqual(2);
  expect(summer).toBeGreaterThanOrEqual(2);

  let asked = await askToDelete(page, "看櫻花那年");
  await expect(asked).toContainText("這段以前是家，靈魂另外留了整段原文，還有一份每次說話都會帶著的摘要。");
  await expect(asked).toContainText("這次沒一起刪，之後就沒有地方可以單獨刪這一段了。");
  await lookAt(page, info, "1-home");
  await page.keyboard.press("Escape");
  await expect(asked).toHaveCount(0);
  await expect(page.locator("aside [role=treeitem]:focus")).toHaveCount(1); // 焦點回到清單
  await askToDelete(page, "看櫻花那年");
  await page.mouse.click(900, 100); // 點外面也是取消
  await expect(asked).toHaveCount(0);
  await expect(row(page, /看櫻花那年/)).toBeVisible();
  expect(await savedMessages(token, "drop-spring")).toHaveLength(2);

  asked = await askToDelete(page, "看櫻花那年");
  await asked.getByRole("button", { name: MINE }).click();
  await expectGone(page, "看櫻花那年");
  expect([archivedFrom(soul, "drop-spring"), archivedFrom(soul, "drop-summer")]).toEqual([spring, summer]);
  expect(carriedSummaries(soul)).toEqual(both);
  await expectClickable(page);

  asked = await askToDelete(page, "去海邊那年");
  await asked.getByRole("button", { name: BOTH }).click();
  await expectGone(page, "去海邊那年");
  expect([archivedFrom(soul, "drop-spring"), archivedFrom(soul, "drop-summer")]).toEqual([spring, 0]);
  expect(carriedSummaries(soul)).toEqual(["drop-spring"]);
  await expectClickable(page);

  // 重新整理不會回來，家照樣聊得下去
  await page.reload();
  await expect(row(page, `${soul}，家對話：賞楓那年`)).toBeVisible();
  await expect(row(page, /看櫻花那年|去海邊那年/)).toHaveCount(0);
  await row(page, `${soul}，家對話：賞楓那年`).getByText(soul).click();
  await sendMessage(page, "刪完之後再說一句");
  await expect.poll(async () => (await modelCalls()).some((call) => call.lastText.includes("刪完之後再說一句"))).toBe(true);
});

test("看別段時被心跳寫了東西的：連靈魂那份、只有一份的，都按一次就刪得掉", async ({ page }) => {
  test.setTimeout(240_000);
  const admin = await adminLogin();
  await disableHooks(admin);
  const soul = "DropCopyBeaten";
  const { email, token } = await newSoulAccount(admin, "drop-copy-beaten", [soul]);
  const image = () => `data:image/png;base64,${randomBytes(920_000).toString("base64")}`;
  await seedChats(token, [
    { id: "drop-beaten", title: "切過又被叫醒", agentId: soul, updatedAt: 30, messages: longHistory("DropBeaten", 10, { withImage: [1, 2, 3, 4, 5, 6, 7], image }) },
    { id: "drop-talked", title: "剛聊過又被叫醒", agentId: soul, updatedAt: 20, messages: longHistory("DropTalked", 1) },
    { id: "drop-other", title: "正在看的這段", agentId: soul, updatedAt: 10, messages: longHistory("DropOther", 1) },
  ]);
  await loginInBrowser(page, email, PASSWORD);
  await splitFromSidebar(page, "切過又被叫醒");
  await expect(page.getByText(/切分好了：較早的 \d+ 輪搬進舊對話庫/)).toBeVisible();
  expect(Object.keys(archivedMessages(soul)).length).toBeGreaterThanOrEqual(2);
  await clickChatInList(page, "剛聊過又被叫醒"); // 這一段在這一頁存過，記著當時的版本
  await say(page, token, "drop-talked", "再說一句");
  await clickChatInList(page, "正在看的這段");

  for (const id of ["drop-beaten", "drop-talked"]) {
    const before = (await savedMessages(token, id)).length;
    await awakenSoulOf(soul, { sessionId: id, initPrompt: "看一下這段" });
    await waitForFinished(token, id);
    expect((await savedMessages(token, id)).length).toBeGreaterThan(before);
  }

  const asked = await askToDelete(page, "切過又被叫醒");
  await asked.getByRole("button", { name: BOTH }).click();
  await expectGone(page, "切過又被叫醒");
  expect(archivedMessages(soul)).toEqual({});
  await deleteChatInList(page, "剛聊過又被叫醒");
  await expectGone(page, "剛聊過又被叫醒");
  await expectClickable(page);
});

test("按下刪除之後別的視窗才說話：先說剛有新內容、什麼都不刪，再按一次才刪", async ({ page, browser }) => {
  test.setTimeout(300_000);
  const admin = await adminLogin();
  await disableHooks(admin);
  const soul = "DropCopySpoken";
  const { email, token } = await newSoulAccount(admin, "drop-copy-spoken", [soul]);
  const image = () => `data:image/png;base64,${randomBytes(920_000).toString("base64")}`;
  await seedChats(token, [
    { id: "drop-said", title: "切過又在手機說", agentId: soul, updatedAt: 30, messages: longHistory("DropSaid", 10, { withImage: [1, 2, 3, 4, 5, 6, 7], image }) },
    { id: "drop-said-plain", title: "一般又在手機說", agentId: soul, updatedAt: 20, messages: longHistory("DropSaidPlain", 1) },
    { id: "drop-said-other", title: "停在這段", agentId: soul, updatedAt: 10, messages: longHistory("DropSaidOther", 1) },
  ]);
  await loginInBrowser(page, email, PASSWORD);
  await splitFromSidebar(page, "切過又在手機說");
  await expect(page.getByText(/切分好了：較早的 \d+ 輪搬進舊對話庫/)).toBeVisible();
  const moved = Object.keys(archivedMessages(soul)).length;
  expect(moved).toBeGreaterThanOrEqual(2);
  await clickChatInList(page, "停在這段");
  await page.waitForLoadState("networkidle");
  const asked = await askToDelete(page, "切過又在手機說"); // 視窗先開著，別處才說話

  const phone = await browser.newContext();
  const other = await phone.newPage();
  await loginInBrowser(other, email, PASSWORD);
  for (const [id, title] of [["drop-said", "切過又在手機說"], ["drop-said-plain", "一般又在手機說"]]) {
    await clickChatInList(other, title);
    await say(other, token, id, `在手機上說的 ${title}`);
    if (id !== "drop-said") continue; // 第二段：這一頁還沒讀到
    // 第一段：這一頁的清單自己重抓了（同一個瀏覽器的別的分頁收合側欄就會），那句話他也還沒看過
    const listed = page.waitForResponse((one) => one.request().method() === "GET" && new URL(one.url()).pathname.endsWith("/ui/sessions"));
    await page.evaluate(() => window.dispatchEvent(new StorageEvent("storage", { key: "touka_sidebar_collapsed" })));
    await (await listed).finished();
  }
  await phone.close();
  const saved = async (id: string) => (await savedMessages(token, id)).map((one) => one.content);
  const [split, plain] = [await saved("drop-said"), await saved("drop-said-plain")];

  await asked.getByRole("button", { name: BOTH }).click();
  await expect(asked.getByRole("alert")).toHaveText("對話剛有新內容，請再按一次。");
  expect(await saved("drop-said")).toEqual(split);
  expect(split).toContain("在手機上說的 切過又在手機說");
  expect(Object.keys(archivedMessages(soul))).toHaveLength(moved);
  await asked.getByRole("button", { name: BOTH }).click();
  await expectGone(page, "切過又在手機說");
  expect(archivedMessages(soul)).toEqual({});

  await expect(page.locator("[data-sonner-toast]")).toHaveCount(0); // 上面那一句收掉了，下面看到的才是新的
  await deleteChatInList(page, "一般又在手機說");
  await expect(page.locator("[data-sonner-toast]").getByText("對話剛有新內容，請再按一次。")).toBeVisible();
  expect(await saved("drop-said-plain")).toEqual(plain);
  await page.getByRole("menuitem", { name: /確認刪除/ }).click();
  await expectGone(page, "一般又在手機說");
  await expectClickable(page);
});

test("在別的視窗改寫了心跳的回覆、把心跳的提示改過重送，或重新產生時回答了它的問題：也先說剛有新內容，再按一次才刪", async ({ page, browser }) => {
  test.setTimeout(240_000);
  const admin = await adminLogin();
  await disableHooks(admin);
  const soul = "DropCopyEdited";
  const { email, token } = await newSoulAccount(admin, "drop-copy-edited", [soul]);
  await seedChats(token, [
    { id: "drop-rewrote", title: "改寫過它的回覆", agentId: soul, updatedAt: 30, messages: longHistory("DropRewrote", 1) },
    { id: "drop-resent", title: "改過它的提示", agentId: soul, updatedAt: 20, messages: longHistory("DropResent", 1) },
    { id: "drop-answered", title: "回答過它的問題", agentId: soul, updatedAt: 15, messages: longHistory("DropAnswered", 1) },
    { id: "drop-edited-other", title: "一直停在這段", agentId: soul, updatedAt: 10, messages: longHistory("DropEditedOther", 1) },
  ]);
  await loginInBrowser(page, email, PASSWORD);
  await clickChatInList(page, "一直停在這段");
  await page.waitForLoadState("networkidle");
  const phone = await browser.newContext();
  const other = await phone.newPage();
  await loginInBrowser(other, email, PASSWORD);

  const press = async (text: string, button: string) => {
    const written = other.locator("[data-item-index]").filter({ hasText: text }).last();
    await written.hover();
    await written.getByTitle(button).click();
  };
  const edit = async (text: string, save: string) => {
    await press(text, "編輯");
    const box = other.locator("[data-item-index] textarea");
    await box.fill(`${await box.inputValue()} 記得提醒我回診`);
    await other.getByRole("button", { name: save }).click();
  };
  const answer = async () => {
    await press(FAKE_TEXT_REPLY, "重新產生");
    const question = other.getByRole("dialog").filter({ hasText: ASK_QUESTION });
    await question.getByRole("textbox").fill("記得提醒我回診");
    await question.getByRole("button", { name: "送出回答" }).click();
    await expect(other.getByText(FAKE_AFTER_TOOL_REPLY)).toBeVisible();
  };

  for (const { id, title, initPrompt, act, more } of [
    { id: "drop-rewrote", title: "改寫過它的回覆", initPrompt: "看一下這段", act: () => edit(FAKE_TEXT_REPLY, "儲存修改"), more: 0 },
    { id: "drop-resent", title: "改過它的提示", initPrompt: "看一下這段", act: () => edit("看一下這段", "儲存並重送"), more: 2 }, // 改過的提示和它的回覆
    { id: "drop-answered", title: "回答過它的問題", initPrompt: askRequest("typed"), act: answer, more: 1 }, // 另一版回覆
  ]) {
    await awakenSoulOf(soul, { sessionId: id, initPrompt });
    await waitForFinished(token, id);
    const saved = async () => (await savedMessages(token, id)).map(({ content, steps }) => JSON.stringify([content, steps]));
    const before = (await saved()).length;
    await clickChatInList(other, title);
    await act();
    await expect.poll(async () => (await saved()).filter((one) => one.includes("回診")).length).toBe(1);
    await expect.poll(async () => (await saved()).length).toBe(before + more);
    await other.waitForLoadState("networkidle");
    const after = await saved();

    await deleteChatInList(page, title);
    await expect(page.locator("[data-sonner-toast]").getByText("對話剛有新內容，請再按一次。")).toBeVisible();
    expect(await saved()).toEqual(after);
    await page.getByRole("menuitem", { name: /確認刪除/ }).click();
    await expectGone(page, title);
    await expect(page.locator("[data-sonner-toast]")).toHaveCount(0); // 收掉了，下一段看到的才是新的
  }
  await phone.close();
  await expectClickable(page);
});

test("切分搬走的：說大約幾則，伺服器查不出來就不給一起刪；沒有第二份的照舊點兩下", async ({ page }, info) => {
  test.setTimeout(240_000);
  const admin = await adminLogin();
  await disableHooks(admin);
  const soul = "DropCopySplit";
  const { email, token } = await newSoulAccount(admin, "drop-copy-split", [soul]);
  const image = () => `data:image/png;base64,${randomBytes(920_000).toString("base64")}`; // 合起來約 8.6 MB：超過 8 MB 才切
  await seedChats(token, [
    { id: "drop-split", title: "搬家的照片", agentId: soul, updatedAt: 20, messages: longHistory("DropSplit", 10, { withImage: [1, 2, 3, 4, 5, 6, 7], image }) },
    { id: "drop-plain", title: "隨口問一句", agentId: soul, updatedAt: 10, messages: longHistory("DropPlain", 1) },
  ]);
  await loginInBrowser(page, email, PASSWORD);
  await splitFromSidebar(page, "搬家的照片");
  await expect(page.getByText(/切分好了：較早的 \d+ 輪搬進舊對話庫/)).toBeVisible();
  const moved = Object.keys(archivedMessages(soul)).length;
  expect(moved).toBeGreaterThanOrEqual(2);

  // 沒有第二份：不開視窗，再按一次就刪
  await deleteChatInList(page, "隨口問一句");
  await expectGone(page, "隨口問一句");
  await expect(page.getByRole("dialog")).toHaveCount(0);

  // 手機寬度：清單在抽屜裡，視窗整塊看得到，取消只關視窗
  await page.setViewportSize({ width: 375, height: 812 });
  await expect(page.getByRole("dialog").getByRole("tree")).toBeVisible();
  let asked = await askToDelete(page, "搬家的照片");
  await expect(asked).toContainText(`較早的約 ${moved} 則以前搬進了靈魂的舊對話庫。只刪你這邊的，它想查還是查得到；裡面有照片的話，它就看不到了。`);
  await lookAt(page, info, "1-split-phone-375");
  const box = (await asked.boundingBox())!;
  expect(box.x).toBeGreaterThanOrEqual(0);
  expect(box.x + box.width).toBeLessThanOrEqual(375);
  expect(box.y + box.height).toBeLessThanOrEqual(812);
  for (const name of [MINE, BOTH, "取消"]) await expect(asked.getByRole("button", { name })).toBeInViewport({ ratio: 1 });
  await asked.getByRole("button", { name: "取消" }).click();
  await expect(asked).toHaveCount(0);
  await expect(page.getByRole("dialog").getByRole("tree")).toBeVisible(); // 抽屜還開著

  // 查不出來：說不知道，不當成沒有，也不給一起刪
  await page.route("**/v1/ui/sessions/drop-split/soul-copy", (route) => route.fulfill({ status: 500, json: {} }));
  asked = await askToDelete(page, "搬家的照片");
  await expect(asked).toContainText("現在查不出靈魂那裡有沒有另外留一份。想連它那份一起刪，請晚一點再來。");
  await expect(asked.getByRole("button", { name: BOTH })).toHaveCount(0);
  await shot(page, info, "2-unknown-phone-375");
  await page.keyboard.press("Escape");
  await expect(asked).toHaveCount(0);
  await page.unroute("**/v1/ui/sessions/drop-split/soul-copy");
  expect(Object.keys(archivedMessages(soul))).toHaveLength(moved);

  // 已經開始刪了：取消和 Esc 都關不掉視窗，刪完才關
  let go!: () => void;
  const held = new Promise<void>((done) => { go = done; });
  await page.route(/drop-split\?with_soul_copy=true$/, async (route) => { await held; await route.continue(); });
  asked = await askToDelete(page, "搬家的照片");
  await asked.getByRole("button", { name: BOTH }).click();
  await expect(asked).toContainText("正在刪…");
  await lookAt(page, info, "3-deleting-phone-375");
  await page.keyboard.press("Escape");
  await asked.getByRole("button", { name: "取消" }).click({ force: true }); // 標成不能按，Playwright 會一直等
  await expect(asked).toContainText("正在刪…");
  expect(Object.keys(archivedMessages(soul))).toHaveLength(moved);
  // 刪除前送出的清單（裡面還有這一段）刪完才回來：不放回清單
  let release!: () => void;
  const late = new Promise<void>((done) => { release = done; });
  let read = 0;
  await page.route(/\/v1\/ui\/sessions$/, async (route) => {
    const list = await (await route.fetch()).json() as object[];
    read += 1;
    await late;
    await route.fulfill({ json: [...list, { ...list[0], id: "drop-late", title: "晚到的清單" }] }); // 看得到這一列，就是這份清單換上了
  });
  await page.evaluate(() => window.dispatchEvent(new StorageEvent("storage")));
  await expect.poll(() => read).toBeGreaterThan(0);
  go();
  await expectGone(page, "搬家的照片");
  expect(archivedMessages(soul)).toEqual({});
  release();
  await expect(row(page, /晚到的清單/)).toBeVisible();
  await expectGone(page, "搬家的照片");
  await page.unroute(/\/v1\/ui\/sessions$/);
  await page.keyboard.press("Escape"); // 收起抽屜
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expectClickable(page);
});
