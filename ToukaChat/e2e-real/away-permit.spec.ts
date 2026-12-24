import { expect, test, type BrowserContext, type Locator, type Page, type TestInfo } from "@playwright/test";
import { newSoulAccount, PASSWORD, seedChats, sendHeld } from "./lib/activity";
import { adminLogin, autonomyConfig, awayPermit, createProject, savedSnapshot, setAwayPermit, stopChat, waitingItems } from "./lib/api";
import { FAKE_AFTER_TOOL_REPLY, paddedWriteRequest, taskRunRequest } from "./lib/constants";
import { holdModelCall, modelHolding, moveToProjectSpace, releaseModel } from "./lib/control";
import { approveButton } from "./lib/hook_checks";
import { clickChatInList, composer, loginInBrowser, openChat, openSideMenu, sendMessage, shot, switchToAuto } from "./lib/ui";

// ADR-0374（第二批 D4b）離開許可的畫面。每則用新的靈魂、帳號、專案與對話；模型扣在半路，這一輪才停得住。
// 沙盒沒有執行器：「許可期間真的跑指令」由 pytest 與真機試用驗，這裡驗畫面說的話和伺服器的狀態對得上。

const OPEN = "離開時繼續工作…";
const START = "開始，我先離開";
const LEAVE = "我先離開";
const STILL_HERE = "我還在";
const END = "結束許可";
const CLEAR = "都看過了，清掉";
const GOAL_LABEL = "審查員照什麼判斷";
const BUDGET_LABEL = "最多花多少（美元）";
const WORKING_AWAY = "你離開了，正照離開許可繼續做。";
const AT_HOME = "你在場，現在照平常的規則。";
const GOAL = "可以跑登入頁的測試；不要動資料庫。<b>x</b>";
const PERMIT_URL = /\/v1\/ui\/sessions\/[^/]+\/away-permit(\?|$)/;
/** 接回串流的兩個入口：把「還有幾秒」改成 2 分鐘，不用真的等一小時（同 presence.spec.ts）。 */
const RESUME_URLS = /\/v1\/ui\/(streams\/active|sessions\/[^/]+\/stream\/state)(\?|$)/;
/** 「沒有出現」「沒有自己跳走」要多等一下才算數。 */
const SETTLED_MS = 1_500;

const button = (scope: Page | Locator, name: string) => scope.getByRole("button", { name, exact: true });
const stopButton = (page: Page) => page.getByTitle("停止", { exact: true });
const banner = (page: Page) => page.getByRole("region", { name: "離開許可開著" });
const chatScroller = (page: Page) => page.locator("[data-virtuoso-scroller]").filter({ has: page.locator("[data-index]") }).first();
/** 離底部還有多遠；跟著最新內容的時候是 0。 */
const fromBottom = (page: Page) =>
  chatScroller(page).evaluate((element) => Math.round(element.scrollHeight - element.scrollTop - element.clientHeight));

interface Ready { chat: string; title: string; email: string; id: string; token: string }

/** 一個新帳號、它的靈魂與一段對話；`project` 要就給它一個自己的專案，放在專用空間裡。 */
async function prepare(name: string, title: string, options: { project?: boolean; messages?: number } = {}): Promise<Ready> {
  const chat = `away-${name.toLowerCase()}`;
  const soul = `Away${name}Soul`;
  const admin = await adminLogin();
  const account = await newSoulAccount(admin, chat, [soul]);
  if (options.project) {
    await createProject(admin, chat, `${title}的專案`, chat);
    moveToProjectSpace(chat, account.id);
  }
  const ids = Array.from({ length: options.messages ?? 0 }, (_, index) => `m${index}`);
  const nodes = ids.map((id, index) => [id, {
    id, parentId: ids[index - 1] ?? null, childrenIds: ids.slice(index + 1, index + 2),
    role: index % 2 === 0 ? "user" : "assistant", content: `先前的第 ${index + 1} 則訊息。\n\n這裡有第二段。`,
  }]);
  await seedChats(account.token, [{
    id: chat, title, agentId: soul, updatedAt: 1, projectId: options.project ? chat : undefined,
    messages: { messages: Object.fromEntries(nodes), currentId: ids.at(-1) ?? null },
  }]);
  return { chat, title, ...account };
}

async function allow(...people: Ready[]): Promise<void> {
  await setAwayPermit(await adminLogin(), {
    enabled: true, accounts: Object.fromEntries(people.map(({ id }) => [id, { max_total_usd: 3 }])),
  });
}

const isPhone = (page: Page) => (page.viewportSize()?.width ?? 0) < 768;

/** 手機寬度的對話清單是蓋在上面的抽屜，第一次進頁面時開著：收起來才看得到對話。 */
async function closeDrawer(page: Page): Promise<void> {
  if (isPhone(page)) await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).toHaveCount(0);
}

async function openConversation(page: Page, title: string): Promise<void> {
  if (isPhone(page) && !(await page.getByRole("dialog").isVisible())) await page.locator("header").getByRole("button").first().click();
  await clickChatInList(page, title);
  await closeDrawer(page);
}

async function reload(page: Page): Promise<void> {
  await page.reload();
  await composer(page).waitFor();
  await closeDrawer(page);
}

/** 按的那顆按鈕不見之後，焦點還留在頁面裡，不是掉回整頁開頭。 */
const expectFocusKept = (page: Page) => expect.poll(() => page.evaluate(() => document.activeElement !== document.body)).toBe(true);

/** 登入、打開對話、換成 Auto（存好了才算），再送一則讓模型扣住：這一輪正在回覆。 */
async function startReplying(page: Page, ready: Ready): Promise<void> {
  await loginInBrowser(page, ready.email, PASSWORD);
  await openConversation(page, ready.title);
  await switchToAuto(page);
  await expect.poll(async () => (await savedSnapshot(ready.token, ready.chat)).session.auth_level).toBe("Auto");
  await sendHeld(page);
}

function permitCall(page: Page, method: "GET" | "POST" | "DELETE") {
  return page.waitForResponse((response) => PERMIT_URL.test(response.url()) && response.request().method() === method);
}

/** 填好送出，回傳伺服器的回應。 */
async function fillAndStart(page: Page, goal: string) {
  const dialog = page.getByRole("dialog");
  await dialog.getByLabel(GOAL_LABEL).fill(goal);
  await dialog.getByLabel(BUDGET_LABEL).fill("2");
  const answered = permitCall(page, "POST");
  await button(dialog, START).click();
  return answered;
}

/** 深色、淺色各一張（換主題不重新載入：對話框裡的字還在）；頁面、對話框、對話都不能橫向捲動。 */
async function lookAt(page: Page, info: TestInfo, step: string, focus?: Locator): Promise<void> {
  for (const theme of ["light", "dark"]) {
    await page.evaluate((newValue) => window.dispatchEvent(new StorageEvent("storage", { key: "touka_theme_mode", newValue })), theme);
    await expect(page.locator("html")).toHaveClass(new RegExp(`(^| )${theme}( |$)`));
    await shot(page, info, `${step}-${theme}`, focus);
  }
  const tooWide = await page.evaluate(() =>
    [document.documentElement, ...document.querySelectorAll("[role=dialog], [data-virtuoso-scroller], section")]
      .filter((element) => element.scrollWidth > element.clientWidth + 1)
      .map((element) => `${element.tagName}.${element.className} ${element.scrollWidth} > ${element.clientWidth}`));
  expect(tooWide, step).toEqual([]);
}

/** 按「結束許可」之後馬上去打字：伺服器晚一點才回來，游標不會被搶走，打的字一個不少。 */
async function endWhileTyping(page: Page): Promise<void> {
  await button(page, OPEN).click();
  expect((await fillAndStart(page, GOAL)).status()).toBe(201);
  let letThrough!: () => void;
  const gate = new Promise<void>((resolve) => { letThrough = resolve; });
  await page.route(PERMIT_URL, async (route) => {
    if (route.request().method() === "DELETE") await gate;
    await route.continue();
  });
  await button(page, END).click();
  const box = page.locator("textarea"); // 回覆中的提示字和平常不一樣，所以不用提示字找
  await box.click();
  await page.keyboard.type("half ");
  letThrough();
  await expect(banner(page)).toHaveCount(0);
  await page.keyboard.type("done");
  await expect(box).toHaveValue("half done");
  await box.fill("");
}

async function mainFlow(name: string, page: Page, context: BrowserContext, info: TestInfo): Promise<void> {
  const ready = await prepare(name, "離開許可", { project: true });
  await allow(ready);
  try {
    await startReplying(page, ready);
    await lookAt(page, info, "0-buttons", button(page, OPEN));
    await button(page, OPEN).click();
    const dialog = page.getByRole("dialog");
    await expect(dialog).toContainText("改檔案不經過審查員");
    await expect(dialog.getByLabel(GOAL_LABEL)).toHaveValue(""); // 不預填：那是審查員的依據
    await expect(dialog.getByLabel(BUDGET_LABEL)).toHaveValue("");
    await expect(button(dialog, START)).toBeDisabled();
    await lookAt(page, info, "1-dialog-top");
    await lookAt(page, info, "2-dialog-bottom", button(dialog, START));

    expect((await fillAndStart(page, GOAL)).status()).toBe(201);
    await expect(dialog).toHaveCount(0);
    await expect(banner(page)).toContainText(/還有 1[12] 小時/);
    await expect(banner(page)).toContainText("最多 $2.00");
    await expect(banner(page)).toContainText(GOAL); // 你寫的字照字面，不當成標籤
    await expect(page.getByText(WORKING_AWAY)).toBeInViewport();
    await expect(button(page, OPEN)).toHaveCount(0);
    await lookAt(page, info, "3-away", banner(page));

    await button(page, STILL_HERE).click();
    await expect(page.getByText(AT_HOME)).toBeVisible();
    await expect(page.getByText(WORKING_AWAY)).toHaveCount(0);
    await lookAt(page, info, "4-back", page.getByText(AT_HOME));
    await button(page, LEAVE).click();
    await expect(page.getByText(WORKING_AWAY)).toBeInViewport();

    const second = await context.newPage();
    await second.goto("/?view=chat");
    await openConversation(second, ready.title);
    await expect(banner(second)).toBeVisible();
    await second.close();

    await reload(page);
    await expect(banner(page)).toBeVisible();
    await expect(page.getByText(WORKING_AWAY)).toBeInViewport();

    const ended = permitCall(page, "DELETE");
    await button(page, END).click();
    expect((await ended).status()).toBe(200);
    await expect(banner(page)).toHaveCount(0);
    await expectFocusKept(page);
    await endWhileTyping(page);
    await expect(button(page, OPEN)).toBeVisible();
    await expect(page.getByText("你結束了離開許可。")).toHaveCount(0); // 自己按的不用再說
  } finally {
    await Promise.allSettled([releaseModel(), stopChat(ready.token, ready.chat)]);
  }
}

async function waitingFlow(name: string, page: Page, info: TestInfo): Promise<void> {
  const ready = await prepare(name, "等你回來的對話");
  const file = "waiting-<b>x</b>.txt";
  const list = button(page, "等你回來：1 件沒有做");
  try {
    await loginInBrowser(page, ready.email, PASSWORD);
    await openConversation(page, ready.title);
    await sendMessage(page, paddedWriteRequest(file));
    await expect(approveButton(page)).toBeVisible();
    await holdModelCall(1); // 卡片收回後模型再被叫一次：扣住，清單要在這一輪結束前就出現
    await button(page, LEAVE).click();
    await expect(approveButton(page)).toHaveCount(0);
    await modelHolding();
    await expect(list).toBeVisible();
    await expect(stopButton(page)).toBeVisible();

    await list.click();
    const section = page.getByRole("region", { name: "等你回來：1 件沒有做" });
    await expect(section).toContainText(file);
    await expect(section).toContainText("你不在，或執行器當時沒在跑，所以沒做");
    await lookAt(page, info, "listed", button(section, CLEAR));
    const cleared = page.waitForResponse((response) => /\/waiting\?through_id=\d+$/.test(response.url()));
    await button(section, CLEAR).click();
    expect((await cleared).status()).toBe(200);
    await expect(list).toHaveCount(0);
    await expectFocusKept(page);

    await releaseModel();
    await expect(stopButton(page)).toHaveCount(0);
    expect(await waitingItems(ready.token, ready.chat)).toEqual([]);
    await reload(page);
    await page.waitForTimeout(SETTLED_MS);
    await expect(list).toHaveCount(0);
  } finally {
    await Promise.allSettled([releaseModel(), stopChat(ready.token, ready.chat)]);
  }
}

/** 貼在最下面的原因不蓋住正要填的欄位：視窗縮成手機跳出鍵盤後的高度，用 Tab 一欄一欄走。 */
async function expectFieldsAboveReason(page: Page, dialog: Locator): Promise<void> {
  const size = page.viewportSize()!;
  await page.setViewportSize({ width: size.width, height: 480 });
  await dialog.evaluate((element) => { element.scrollTop = 0; });
  await dialog.getByLabel(GOAL_LABEL).focus();
  for (const label of [BUDGET_LABEL, "多久（小時）", "每一輪最多做幾步"]) {
    await page.keyboard.press("Tab");
    const field = dialog.getByLabel(label);
    await expect(field).toBeFocused();
    const bottom = await field.evaluate((element) => element.getBoundingClientRect().bottom);
    const reason = await dialog.getByRole("alert").evaluate((element) => element.getBoundingClientRect().top);
    expect(bottom, label).toBeLessThanOrEqual(reason);
  }
  await page.setViewportSize(size);
}

/** 金額填好的時候那一輪剛好結束：開始鍵停用，眼前就看得到為什麼，不用往上捲。 */
async function turnEndsWhileFilling(name: string, page: Page, info: TestInfo): Promise<void> {
  const ready = await prepare(name, "填到一半", { project: true });
  await allow(ready);
  try {
    await startReplying(page, ready);
    await button(page, OPEN).click();
    const dialog = page.getByRole("dialog");
    await dialog.getByLabel(GOAL_LABEL).fill(GOAL);
    await dialog.getByLabel(BUDGET_LABEL).fill("2");
    await button(dialog, START).scrollIntoViewIfNeeded();
    await expect(button(dialog, START)).toBeEnabled();
    await expect(dialog.getByRole("alert")).toHaveCount(0);
    await releaseModel();
    await expect(dialog.getByRole("alert")).toHaveText("它現在沒有在回覆。先傳訊息交代要做什麼，它開始回覆之後再按。");
    await expect(dialog.getByRole("alert")).toBeInViewport({ ratio: 1 });
    await expect(button(dialog, START)).toBeDisabled();
    await expect(dialog.getByLabel(GOAL_LABEL)).toHaveValue(GOAL);
    await lookAt(page, info, "midway", button(dialog, START));
    await expectFieldsAboveReason(page, dialog);
    await page.keyboard.press("Escape");
    await expect(dialog).toHaveCount(0);
    await expect(button(page, OPEN)).toHaveCount(0);
    await expectFocusKept(page);
  } finally {
    await Promise.allSettled([releaseModel(), stopChat(ready.token, ready.chat)]);
  }
}

/** 重新開頁再走到安全設定的「離開許可」。 */
async function permitSettings(page: Page): Promise<Locator> {
  await openChat(page);
  await openSideMenu(page);
  await page.getByRole("menuitem", { name: "設定", exact: true }).click();
  await page.getByText("系統管理", { exact: true }).first().click();
  await page.getByText("安全設定", { exact: true }).first().click();
  const section = page.locator("section").filter({ has: page.getByRole("heading", { name: "離開許可", exact: true }) });
  await expect(section.getByRole("switch", { name: "允許使用離開許可" })).toBeVisible();
  return section;
}

async function saveSettings(page: Page, name: string): Promise<void> {
  const saved = page.waitForResponse((response) => /\/autonomy$/.test(response.url()) && response.request().method() === "POST");
  await button(page, name).click();
  expect((await saved).status()).toBe(200);
}

test.afterEach(async () => {
  await Promise.allSettled([releaseModel(), adminLogin().then((token) => setAwayPermit(token, { enabled: false, accounts: {} }))]);
});

test("設定：打開並勾選帳號，重新開頁還在、其他設定不變；開著的舊分頁不會把別處關掉的帶回來", async ({ page, context }, info) => {
  const [first, second] = [await prepare("SettingsA", "設定甲"), await prepare("SettingsB", "設定乙")];
  const token = await adminLogin();
  const before = await autonomyConfig(token);
  await loginInBrowser(page);
  const section = await permitSettings(page);
  const checkbox = (scope: Locator, { email }: Ready) => scope.getByRole("checkbox", { name: email });
  await expect(section.getByText("管理員：不用勾，開關打開就能用，一張最多 US$1,000").first()).toBeVisible();
  await section.getByRole("switch", { name: "允許使用離開許可" }).click();
  await checkbox(section, first).click();
  const amount = section.getByLabel(`${first.email} 一張最多（美元）`);
  const badAmount = section.getByRole("alert").filter({ hasText: "請填大於 0、不超過 US$1,000 的金額，才能儲存。" });
  await amount.press("End");
  for (const left of ["2", ""]) { // 20 用倒退鍵清空：不會悄悄存成剩下的 2
    await amount.press("Backspace");
    await expect(amount).toHaveValue(left);
  }
  await expect(badAmount).toBeVisible();
  await expect(button(section, "儲存離開許可")).toBeDisabled();
  await amount.pressSequentially("5000"); // 也不會悄悄存成打到一半的 500
  await expect(badAmount).toBeVisible();
  await expect(button(section, "儲存離開許可")).toBeDisabled();
  await lookAt(page, info, "settings-over", section.getByRole("alert"));
  await amount.fill("3");
  await expect(badAmount).toHaveCount(0);
  await lookAt(page, info, "settings", button(section, "儲存離開許可"));
  await saveSettings(page, "儲存離開許可");
  const saved = { enabled: true, accounts: { [first.id]: { max_total_usd: 3 } } };
  expect(await autonomyConfig(token)).toEqual({ ...before, away_permit: saved });
  await page.setViewportSize({ width: 375, height: 812 });
  await expect(page.getByRole("dialog")).toBeVisible(); // 縮成手機寬度會換版面、整頁重新掛上，對話清單的抽屜也會打開
  await closeDrawer(page);
  await lookAt(page, info, "settings-phone", section.getByLabel(`${first.email} 一張最多（美元）`));
  await page.setViewportSize({ width: 1280, height: 720 });

  const old = await context.newPage(); // 這一頁停在現在的樣子：開著、勾了甲
  const oldSection = await permitSettings(old);
  await expect(checkbox(oldSection, first)).toBeChecked();
  const again = await permitSettings(page);
  await expect(again.getByRole("switch", { name: "允許使用離開許可" })).toBeChecked();
  await expect(again.getByLabel(`${first.email} 一張最多（美元）`)).toHaveValue("3");
  await checkbox(again, first).click();
  await saveSettings(page, "儲存離開許可");
  const relaxation = page.locator("#relaxation-readonly_commands");
  await expect(relaxation).toBeChecked();
  await relaxation.click();
  await saveSettings(page, "儲存開關");

  try {
    await checkbox(oldSection, second).click();
    await oldSection.getByLabel(`${first.email} 一張最多（美元）`).fill("1"); // 甲在別頁取消了：只改金額不會加回去
    await saveSettings(old, "儲存離開許可");
    const after = await autonomyConfig(token);
    expect(after.away_permit).toEqual({ enabled: true, accounts: { [second.id]: { max_total_usd: 20 } } });
    expect(after.relaxations).toEqual({ ...before.relaxations, readonly_commands: false });
  } finally {
    await relaxation.click();
    await saveSettings(page, "儲存開關");
  }
});

test("開許可：照許可做、我還在、再離開、第二個分頁、結束", async ({ page, context }, info) => {
  await mainFlow("Main", page, context, info);
});

test("等你回來：離開後收回的那一件馬上列出，檔名照字面，看完清掉", async ({ page }, info) => {
  await waitingFlow("Waiting", page, info);
});

test.describe("手機", () => {
  test.use({ viewport: { width: 375, height: 812 } });

  test("手機：開許可到結束，不橫向捲動", async ({ page, context }, info) => {
    await mainFlow("PhoneMain", page, context, info);
  });

  test("手機：等你回來，不橫向捲動", async ({ page }, info) => {
    await waitingFlow("PhoneWaiting", page, info);
  });

  test("手機：不能開的原因，一打開對話框就看得到", async ({ page }, info) => {
    const ready = await prepare("PhoneBlocked", "沒有專案");
    await allow(ready);
    try {
      await startReplying(page, ready);
      await button(page, OPEN).click();
      const reason = page.getByRole("dialog").getByText("這段對話要先連到你自己的專案，而且專案要放在專用空間裡。").first();
      await expect(reason).toBeInViewport({ ratio: 1 });
      await lookAt(page, info, "blocked-top");
    } finally {
      await Promise.allSettled([releaseModel(), stopChat(ready.token, ready.chat)]);
    }
  });

  test("手機：填到一半那一輪結束了，開始鍵旁邊看得到原因；關掉後焦點還在頁面裡", async ({ page }, info) => {
    await turnEndsWhileFilling("PhoneMidway", page, info);
  });
});

test("填到一半那一輪結束了：開始鍵旁邊看得到原因；關掉後焦點還在頁面裡", async ({ page }, info) => {
  await turnEndsWhileFilling("Midway", page, info);
});

test("兩個分頁各填一張：第二頁不會以為開好了，字還在", async ({ page, context }, info) => {
  const ready = await prepare("Tabs", "兩個分頁", { project: true });
  await allow(ready);
  try {
    await startReplying(page, ready);
    const second = await context.newPage();
    await second.goto("/?view=chat");
    await openConversation(second, ready.title);
    await button(second, OPEN).click();
    // 先扣住第二頁讀狀態的請求：不然第一頁一開，推送就讓開始鍵停用，走不到「送出才被拒絕」
    let letThrough!: () => void;
    const gate = new Promise<void>((resolve) => { letThrough = resolve; });
    await second.route(PERMIT_URL, async (route) => {
      if (route.request().method() === "GET") await gate;
      await route.continue();
    });

    await button(page, OPEN).click();
    expect((await fillAndStart(page, GOAL)).status()).toBe(201);

    expect((await fillAndStart(second, "另一頁寫的話")).status()).toBe(409);
    letThrough();
    const dialog = second.getByRole("dialog");
    await expect(dialog).toContainText("你填的內容沒有用上。你現在算不算離開，看輸入框上方的提示");
    await expect(dialog).toContainText(GOAL);
    await expect(dialog.getByLabel(GOAL_LABEL)).toHaveValue("另一頁寫的話");
    await expect(button(dialog, START)).toBeDisabled();
    await button(dialog, START).scrollIntoViewIfNeeded();
    await expect(dialog.getByRole("alert")).toHaveText("這段對話已經有一張開著的許可，你填的內容沒有用上。");
    await expect(dialog.getByRole("alert")).toBeInViewport({ ratio: 1 });
    await lookAt(second, info, "refused", button(dialog, START));
  } finally {
    await Promise.allSettled([releaseModel(), stopChat(ready.token, ready.chat)]);
  }
});

test("停止之後說明許可為什麼結束、花了多少，按「知道了」就不再出現", async ({ page }, info) => {
  const ready = await prepare("Ended", "許可結束", { project: true });
  await allow(ready);
  const why = page.getByText("這一輪被停止或剛好結束，離開許可跟著結束了。");
  try {
    await startReplying(page, ready);
    await button(page, OPEN).click();
    expect((await fillAndStart(page, GOAL)).status()).toBe(201);
    await expect(banner(page)).toBeVisible();
    await stopButton(page).click();
    await expect(why).toBeVisible();
    await expect(page.getByText(/^共花 \$/)).toBeVisible();
    await expect(banner(page)).toHaveCount(0);
    await lookAt(page, info, "why", why);

    await reload(page);
    await expect(why).toBeVisible();
    await button(page, "知道了").click();
    await expect(why).toHaveCount(0);
    expect((await awayPermit(ready.token, ready.chat)).permit?.ended_reason).toBe("stopped"); // 伺服器還留著，是畫面不再說
    await reload(page);
    await page.waitForTimeout(SETTLED_MS);
    await expect(why).toHaveCount(0);
  } finally {
    await Promise.allSettled([releaseModel(), stopChat(ready.token, ready.chat)]);
  }
});

test("誰看不到：沒勾選的只有「我先離開」；勾了但沒有專案的說明原因", async ({ page, browser }, info) => {
  const [unlisted, listed] = [await prepare("Unlisted", "沒勾選"), await prepare("NoProject", "沒有專案")];
  await allow(listed);
  const other = await browser.newContext({ baseURL: info.project.use.baseURL, locale: "zh-TW" });
  try {
    const read = permitCall(page, "GET");
    await startReplying(page, unlisted);
    expect((await (await read).json()).maximum_usd).toBeNull();
    await expect(button(page, LEAVE)).toBeVisible();
    await expect(button(page, OPEN)).toHaveCount(0);
    await stopButton(page).click();
    await expect(stopButton(page)).toHaveCount(0);
    await releaseModel();

    const theirs = await other.newPage();
    await startReplying(theirs, listed);
    await button(theirs, OPEN).click();
    const dialog = theirs.getByRole("dialog");
    await expect(dialog).toContainText("這段對話要先連到你自己的專案，而且專案要放在專用空間裡。");
    await expect(dialog).toContainText("必填，最多 $3.00");
    await dialog.getByLabel(GOAL_LABEL).fill(GOAL);
    await dialog.getByLabel(BUDGET_LABEL).fill("2");
    await expect(button(dialog, START)).toBeDisabled();
    await lookAt(theirs, info, "needs-project", dialog.getByLabel(GOAL_LABEL));
  } finally {
    await Promise.allSettled([releaseModel(), stopChat(unlisted.token, unlisted.chat), stopChat(listed.token, listed.chat)]);
    await other.close();
  }
});

test("快到點的預告：訊息往上捲也看得到，也不會把畫面拉回最下面", async ({ page }, info) => {
  const ready = await prepare("Notice", "預告", { messages: 30 });
  try {
    await loginInBrowser(page, ready.email, PASSWORD);
    await openConversation(page, ready.title);
    await sendHeld(page);
    await page.route(RESUME_URLS, async (route) => {
      const response = await route.fetch();
      const near = (await response.text()).replace(/"lapse_in_seconds":\s*[\d.]+/g, '"lapse_in_seconds":120');
      await route.fulfill({ response, body: near });
    });
    await reload(page);
    const notice = page.getByRole("status").filter({ hasText: "分鐘沒操作，就當你離開了：之後不再開始新的指令，刪檔、派子代理和要你核准的動作也直接不做；已經在跑的指令會繼續。" });
    await expect(notice).toBeInViewport({ ratio: 1 });
    // 打開對話時會自己捲到最新一則，等它捲完再往上捲
    await page.waitForTimeout(SETTLED_MS);
    await expect.poll(() => fromBottom(page)).toBeLessThanOrEqual(4);
    await chatScroller(page).hover();
    await expect(async () => {
      await page.mouse.wheel(0, -5_000);
      await expect(page.getByText("先前的第 1 則訊息。")).toBeInViewport({ timeout: 500 });
    }).toPass();
    await page.waitForTimeout(SETTLED_MS);
    await expect(page.getByText("先前的第 1 則訊息。")).toBeInViewport();
    await expect(notice).toBeInViewport({ ratio: 1 });
    await expect(button(page, STILL_HERE)).toBeInViewport({ ratio: 1 });
    await lookAt(page, info, "scrolled-up");
    await button(page, STILL_HERE).click();
    await expect(notice).toHaveCount(0);
    await expect(page.getByText("先前的第 1 則訊息。")).toBeInViewport();
  } finally {
    await Promise.allSettled([releaseModel(), stopChat(ready.token, ready.chat)]);
  }
});

test("一輪很長、一直有工具卡時，畫面跟著最新的內容", async ({ page }, info) => {
  const ready = await prepare("Follow", "跟著捲", { messages: 30 });
  const tasks = page.getByRole("region", { name: "任務清單" });
  try {
    await loginInBrowser(page, ready.email, PASSWORD);
    await openConversation(page, ready.title);
    await sendMessage(page, taskRunRequest(true));
    for (let step = 1; step <= 3; step += 1) {
      await expect.poll(async () => {
        if (await approveButton(page).isVisible()) await approveButton(page).click();
        return tasks.isVisible();
      }).toBe(true);
      await modelHolding();
      await expect.poll(() => fromBottom(page), { message: `step ${step}` }).toBeLessThanOrEqual(4);
      await expect(button(page, LEAVE)).toBeInViewport();
      await shot(page, info, `step-${step}`);
      await releaseModel();
    }
    await expect(page.getByText(FAKE_AFTER_TOOL_REPLY)).toBeInViewport();
    await expect.poll(() => fromBottom(page)).toBeLessThanOrEqual(4);
  } finally {
    await Promise.allSettled([releaseModel(), stopChat(ready.token, ready.chat)]);
  }
});
