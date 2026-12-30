import { expect, test, type Browser, type BrowserContext, type Page } from "@playwright/test";
import { newSoulAccount, PASSWORD, row, savedHints, seedChats, sendHeld, setTabVisibility, SNAPSHOT_URL } from "./lib/activity";
import { adminLogin, awakenSoulOf, savedMessages, setChatHome, waitForFinished } from "./lib/api";
import { FAKE_TEXT_REPLY, LONG_REPLY_HEAD, LONG_REPLY_REQUEST, MODEL_HOLD_REQUEST, WEB_ORIGIN } from "./lib/constants";
import { releaseModel } from "./lib/control";
import { asked, distanceToBottom, longHistory, overList, topSpot, trackSpot, wheelUntil } from "./lib/history";
import { clickChatInList, expectNoSaveNotice, loginInBrowser, sendMessage, setChatAsHome, shot } from "./lib/ui";

// 開著的對話跟上別處（live-refresh，ADR-0081 修訂 2026-12-08）：別的視窗送的、心跳寫的，不用按 F5。

let adminToken = "";

test.beforeAll(async () => {
  adminToken = await adminLogin();
});

test.afterEach(async () => {
  await releaseModel();
});

/** 聊天區裡的這段文字（不算側欄的對話名稱）。 */
function inChat(page: Page, text: string) {
  return page.getByRole("main").getByText(text, { exact: true });
}

async function openBoth(browser: Browser, email: string, title: string): Promise<{ a: Page; b: Page; contexts: BrowserContext[] }> {
  const contexts = [
    await browser.newContext({ baseURL: WEB_ORIGIN, locale: "zh-TW" }),
    await browser.newContext({ baseURL: WEB_ORIGIN, locale: "zh-TW" }),
  ];
  const [a, b] = [await contexts[0].newPage(), await contexts[1].newPage()];
  for (const page of [a, b]) {
    await loginInBrowser(page, email, PASSWORD);
    await clickChatInList(page, title);
  }
  return { a, b, contexts };
}

async function savedReplies(token: string, sessionId: string): Promise<number> {
  return (await savedMessages(token, sessionId)).filter((message) => message.role === "assistant" && message.content === FAKE_TEXT_REPLY).length;
}

test("A 視窗送，B 不按 F5：活動查詢帶出別處的串流，B 接上看到這一輪與回覆，兩邊都不跳保存提示", async ({ browser }, info) => {
  const soul = "LiveOther";
  const { email, token } = await newSoulAccount(adminToken, "live-other", [soul]);
  await seedChats(token, [{ id: "live-other-a", title: "兩窗甲", agentId: soul, updatedAt: 1 }]);
  const { a, b, contexts } = await openBoth(browser, email, "兩窗甲");
  try {
    // B 沒有收到切回前景的事件：接上只可能是活動查詢的訊號
    await b.evaluate(() => {
      const seen = { count: 0 };
      Object.assign(window, { e2eForeground: seen });
      window.addEventListener("focus", () => { seen.count += 1; });
      document.addEventListener("visibilitychange", () => { seen.count += 1; });
    });
    const remote = b.waitForResponse(async (response) => new URL(response.url()).pathname === "/v1/ui/activity" &&
      ((await response.json()) as { streams: string[] }).streams.includes("live-other-a"));
    await sendHeld(a);
    await remote;
    await expect(row(b, "兩窗甲，回覆中")).toBeVisible();
    await expect(inChat(b, MODEL_HOLD_REQUEST)).toBeVisible();
    await shot(b, info, "b-follows-turn");
    await releaseModel();
    await expect(inChat(a, FAKE_TEXT_REPLY).first()).toBeVisible();
    await expect(inChat(b, FAKE_TEXT_REPLY).first()).toBeVisible();
    await shot(b, info, "b-sees-reply");
    expect(await b.evaluate(() => (window as unknown as { e2eForeground: { count: number } }).e2eForeground.count)).toBe(0);
    await expectNoSaveNotice(a);
    await expectNoSaveNotice(b);
    expect(await savedReplies(token, "live-other-a")).toBe(1);
  } finally {
    for (const context of contexts) await context.close();
  }
});

test("B 分頁在背景時 A 跑完：B 切回前景馬上看到", async ({ browser }, info) => {
  const soul = "LiveLong";
  const { email, token } = await newSoulAccount(adminToken, "live-long", [soul]);
  await seedChats(token, [{ id: "live-long-a", title: "長回合甲", agentId: soul, updatedAt: 1 }]);
  const { a, b, contexts } = await openBoth(browser, email, "長回合甲");
  try {
    await setTabVisibility(b, "hidden");
    await sendHeld(a);
    await releaseModel();
    await expect(inChat(a, FAKE_TEXT_REPLY).first()).toBeVisible();
    await expect.poll(() => savedReplies(token, "live-long-a")).toBe(1);
    await expect(inChat(b, FAKE_TEXT_REPLY)).toHaveCount(0);
    await setTabVisibility(b, "visible");
    await expect(inChat(b, FAKE_TEXT_REPLY).first()).toBeVisible({ timeout: 5_000 });
    await shot(b, info, "b-back");
    await expectNoSaveNotice(b);
  } finally {
    for (const context of contexts) await context.close();
  }
});

test("B 在回合中重新整理接回同一輪：兩邊跑完都不跳保存提示", async ({ browser }, info) => {
  const soul = "LiveResume";
  const { email, token } = await newSoulAccount(adminToken, "live-resume", [soul]);
  await seedChats(token, [{ id: "live-resume-a", title: "接回甲", agentId: soul, updatedAt: 1 }]);
  const { a, b, contexts } = await openBoth(browser, email, "接回甲");
  try {
    await sendHeld(a);
    const checked = b.waitForResponse((response) => response.url().includes("/v1/ui/streams/active"));
    await b.reload();
    await checked;
    await expect(inChat(b, MODEL_HOLD_REQUEST)).toBeVisible();
    await releaseModel();
    await expect(inChat(a, FAKE_TEXT_REPLY).first()).toBeVisible();
    await expect(inChat(b, FAKE_TEXT_REPLY).first()).toBeVisible();
    await expect.poll(() => savedReplies(token, "live-resume-a")).toBe(1);
    await shot(b, info, "b-after");
    await expectNoSaveNotice(a);
    await expectNoSaveNotice(b);
  } finally {
    for (const context of contexts) await context.close();
  }
});

test("回合前送出的清單請求晚到：畫面不退回送出前", async ({ page }, info) => {
  const soul = "LiveLate";
  const { email, token } = await newSoulAccount(adminToken, "live-late", [soul]);
  await seedChats(token, [{ id: "live-late-a", title: "晚到甲", agentId: soul, updatedAt: 1 }]);
  await loginInBrowser(page, email, PASSWORD);
  await clickChatInList(page, "晚到甲");
  await page.waitForLoadState("networkidle");

  let deliver!: () => void;
  const gate = new Promise<void>((resolve) => { deliver = resolve; });
  let markFetched!: () => void;
  const fetched = new Promise<void>((resolve) => { markFetched = resolve; });
  let armed = true;
  await page.route(/\/v1\/ui\/sessions$/, async (route) => {
    if (!armed || route.request().method() !== "GET") return route.continue();
    armed = false;
    const response = await route.fetch();
    markFetched();
    await gate;
    await route.fulfill({ response });
  });
  // 別的分頁寫了瀏覽器儲存區：這一頁重抓清單，拿到的是送出前的樣子
  await page.evaluate(() => window.dispatchEvent(new StorageEvent("storage", { key: "e2e-other-tab" })));
  await fetched;

  const mine = "晚到之前送的這一則";
  await sendMessage(page, mine);
  await expect(inChat(page, FAKE_TEXT_REPLY).first()).toBeVisible();
  await expect.poll(() => savedReplies(token, "live-late-a")).toBe(1);
  const late = page.waitForResponse((response) => /\/v1\/ui\/sessions$/.test(new URL(response.url()).pathname));
  deliver();
  await late;
  await page.waitForLoadState("networkidle");
  await shot(page, info, "after-late-list");
  await expect(inChat(page, mine)).toBeVisible();
  await expect(inChat(page, FAKE_TEXT_REPLY).first()).toBeVisible();
});

test("A 視窗換了家並聊過，B 不按 F5 點新家：清單比單筆存檔晚回來，家照樣跟上", async ({ browser }, info) => {
  const soul = "LiveHome";
  const { email, token } = await newSoulAccount(adminToken, "live-home", [soul]);
  await seedChats(token, [
    { id: "live-home-old", title: "原本的家", agentId: soul, updatedAt: 30 },
    { id: "live-home-new", title: "後來的家", agentId: soul, updatedAt: 20 },
    { id: "live-home-side", title: "旁邊的對話", agentId: soul, updatedAt: 10 },
  ]);
  await setChatHome(token, "live-home-old", soul);
  const { a, b, contexts } = await openBoth(browser, email, "旁邊的對話");
  try {
    await setChatAsHome(a, "後來的家");
    const newHome = `${soul}，家對話：後來的家`;
    await row(a, newHome).getByText(soul).click();
    await sendMessage(a, "在新家說的話");
    await expect(inChat(a, FAKE_TEXT_REPLY).first()).toBeVisible();
    await expect.poll(() => savedReplies(token, "live-home-new")).toBe(1);
    await expect(row(b, `${soul}，家對話：原本的家`)).toBeVisible();

    // B 點新家：同時重抓清單、讀那段的存檔接回剛結束的一輪。扣住清單，等存檔先到
    let deliver!: () => void;
    const gate = new Promise<void>((resolve) => { deliver = resolve; });
    await b.route(/\/v1\/ui\/sessions$/, async (route) => {
      const response = await route.fetch();
      await gate;
      await route.fulfill({ response });
    });
    const read = b.waitForResponse(/\/v1\/ui\/sessions\/live-home-new\?snapshot=true$/);
    const listed = b.waitForResponse(/\/v1\/ui\/sessions$/);
    await b.getByRole("treeitem", { name: /^後來的家/ }).click();
    await (await read).finished();
    await expect(inChat(b, FAKE_TEXT_REPLY).first()).toBeVisible();
    deliver();
    await listed;
    await expect(row(b, newHome)).toBeVisible();
    await shot(b, info, "b-follows-home");
    await expect(b.getByRole("treeitem", { name: /家對話：/ })).toHaveCount(1);
  } finally {
    for (const context of contexts) await context.close();
  }
});

test("心跳寫進開著的對話：不用點，內容自己更新、提示不留著，再送一則正常", async ({ page }, info) => {
  const soul = "LivePulse";
  const { email, token } = await newSoulAccount(adminToken, "live-pulse", [soul]);
  await seedChats(token, [{ id: "live-pulse-a", title: "心跳甲", agentId: soul, updatedAt: 1 }]);
  await loginInBrowser(page, email, PASSWORD);
  await clickChatInList(page, "心跳甲");

  await awakenSoulOf(soul, { sessionId: "live-pulse-a" });
  await waitForFinished(token, "live-pulse-a");
  await expect(inChat(page, FAKE_TEXT_REPLY).first()).toBeVisible();
  await expect(page.getByRole("button", { name: "點一下更新" })).toHaveCount(0);
  await shot(page, info, "updated");

  const followUp = "自己更新之後的下一則";
  await sendMessage(page, followUp);
  await expect.poll(async () => (await savedMessages(token, "live-pulse-a"))
    .some((message) => message.role === "user" && message.content === followUp)).toBe(true);
  // 接在心跳那則回覆後面，不是接在打開對話時的位置（ADR-0357）
  const saved = await savedMessages(token, "live-pulse-a");
  const mine = saved.find((message) => message.content === followUp);
  expect(saved.find((message) => message.id === mine?.parentId)).toMatchObject({ role: "assistant", content: FAKE_TEXT_REPLY });
  await expect(savedHints(page)).toHaveCount(0);
});

/** 心跳寫一次，等這一頁讀到有新回覆的存檔。 */
async function beatInto(page: Page, token: string, { soul, id, initPrompt }: { soul: string; id: string; initPrompt?: string }): Promise<void> {
  const before = (await savedMessages(token, id)).length;
  const read = page.waitForResponse(async (response) => SNAPSHOT_URL.test(response.url()) &&
    Object.values(((await response.json()) as { session: { messages: { messages: Record<string, { role: string }> } } }).session.messages.messages)
      .slice(before).some(({ role }) => role === "assistant"));
  await awakenSoulOf(soul, { sessionId: id, initPrompt });
  await read;
}

test("長對話按 Home 再按 End：真的到最底，之後寫進來的照樣跟著", async ({ page }) => {
  const [soul, id] = ["LiveEnd", "live-end-a"];
  const { email, token } = await newSoulAccount(adminToken, "live-end", [soul]);
  await seedChats(token, [{ id, title: "長對話甲", agentId: soul, updatedAt: 1, messages: longHistory("尾", 25) }]); // 最後一則是一句話，比清單矮
  await loginInBrowser(page, email, PASSWORD);
  await clickChatInList(page, "長對話甲");
  await expect.poll(() => distanceToBottom(page)).toBeLessThanOrEqual(2);
  await page.waitForTimeout(500); // 打開後晚 200 毫秒還會捲一次
  await overList(page);
  await page.mouse.down(); // 點一下訊息，焦點就在清單上
  await page.mouse.up();
  await expect(page.locator("[data-virtuoso-scroller]")).toBeFocused();
  const homeThenEnd = async () => {
    await page.keyboard.press("Home");
    await page.waitForTimeout(800); // 邊捲邊量高度，不一定停在最頂端
    expect(await distanceToBottom(page)).toBeGreaterThan(1_000);
    await page.keyboard.press("End");
    await page.waitForTimeout(1_200);
    expect(await distanceToBottom(page)).toBeLessThanOrEqual(2);
  };
  await homeThenEnd();
  await beatInto(page, token, { soul, id, initPrompt: LONG_REPLY_REQUEST });
  await expect(page.getByText(LONG_REPLY_HEAD)).toBeInViewport();
  await expect.poll(() => distanceToBottom(page)).toBeGreaterThan(1_000); // 停在很長那則的開頭
  await homeThenEnd(); // 到的是它的結尾
});

test("往上捲看舊訊息時，心跳和別的視窗寫進來：畫面不動；在底部時照樣跟著，自己送出照舊到底部", async ({ browser }, info) => {
  const soul = "LiveScroll";
  const id = "live-scroll-a";
  const { email, token } = await newSoulAccount(adminToken, "live-scroll", [soul]);
  await seedChats(token, [{ id, title: "捲動甲", agentId: soul, updatedAt: 1, messages: longHistory("捲", 10) }]);
  const { a, b, contexts } = await openBoth(browser, email, "捲動甲");
  const beat = (initPrompt?: string) => beatInto(a, token, { soul, id, initPrompt });
  try {
    await expect.poll(() => distanceToBottom(a)).toBeLessThanOrEqual(2);
    await wheelUntil(a, async () => (await topSpot(a)).mark === asked("捲", 5), -60); // 那則不高，一格 250 會整則跳過
    const { mark } = await topSpot(a);
    const y = (await trackSpot(a, mark, 500)).at(-1);
    const stays = async () => expect(await trackSpot(a, mark, 1_500)).toEqual([y]);
    await beat();
    await stays();
    await shot(a, info, "still-reading");

    await sendHeld(b);
    await expect(a.getByTitle("停止", { exact: true })).toBeVisible(); // A 接上了別的視窗送的那一輪
    await stays();
    await releaseModel();
    await expect(a.getByTitle("停止", { exact: true })).toHaveCount(0);
    await stays();

    await a.getByTitle("跳至底部").click(); // 寫進來的真的都在下面
    await expect(inChat(a, MODEL_HOLD_REQUEST)).toBeInViewport();
    await expect.poll(() => distanceToBottom(a)).toBeLessThanOrEqual(2);

    // 往上捲過又回到底部：照樣跟著。跟過去的那則比畫面長、停在它的開頭，之後又多的也跟著
    await overList(a);
    await a.mouse.wheel(0, -600);
    await expect.poll(() => distanceToBottom(a)).toBeGreaterThan(100);
    await wheelUntil(a, async () => (await distanceToBottom(a)) <= 2, 250);
    await beat(LONG_REPLY_REQUEST);
    await expect(a.getByText(LONG_REPLY_HEAD)).toBeInViewport();
    await expect.poll(() => distanceToBottom(a)).toBeGreaterThan(1_000);
    await shot(a, info, "followed-long");
    await beat();
    await expect.poll(() => distanceToBottom(a)).toBeLessThanOrEqual(2);
    await expect(inChat(a, FAKE_TEXT_REPLY).last()).toBeInViewport();

    // 在底部滾過頭，過了一會兒最後一則自己變高（像圖晚一點才載入）：不算他往上捲，照樣跟著
    for (let i = 0; i < 3; i += 1) await a.mouse.wheel(0, 200);
    await a.waitForTimeout(1_500);
    await a.locator("[data-item-index]").last().evaluate((last) => { (last.firstElementChild as HTMLElement).style.paddingBottom = "300px"; });
    await expect.poll(() => distanceToBottom(a)).toBeGreaterThan(100);
    await a.waitForTimeout(500); // 讓清單把「不在底部」說完
    await beat();
    await expect.poll(() => distanceToBottom(a)).toBeLessThanOrEqual(2);

    await a.mouse.wheel(0, -2_000);
    await expect.poll(() => distanceToBottom(a)).toBeGreaterThan(1_000);
    await sendMessage(a, "往上捲著的時候自己送出的");
    await expect(a.locator("[data-item-index]").getByText("往上捲著的時候自己送出的")).toBeInViewport();
    await expect(a.getByTitle("停止", { exact: true })).toHaveCount(0);
    await expect.poll(() => distanceToBottom(a)).toBeLessThanOrEqual(2);
  } finally {
    for (const context of contexts) await context.close();
  }
});

// 心跳寫的那兩則，上一則沒有記著它們；畫面自己補得起來，存檔也要跟著補，之後才對得上（ADR-0387 決定 2）
async function heartbeatChat(name: string, soul: string, id: string, title: string): Promise<{ email: string; token: string }> {
  const account = await newSoulAccount(adminToken, name, [soul]);
  await seedChats(account.token, [{ id, title, agentId: soul, updatedAt: 1, messages: { messages: {
    q: { id: "q", role: "user", content: "早安", parentId: null, childrenIds: ["r"], timestamp: 1 },
    r: { id: "r", role: "assistant", content: "早", parentId: "q", childrenIds: [], timestamp: 2 },
  }, currentId: "r" } }]);
  return account;
}

/** 說一句：存進去、有回覆、收尾也存完，沒有保存失敗的提示。 */
async function sayAndSave(page: Page, token: string, id: string, text: string): Promise<void> {
  const before = await savedReplies(token, id);
  await sendMessage(page, text);
  await expect.poll(async () => (await savedMessages(token, id)).some((message) => message.content === text)).toBe(true);
  await expect.poll(() => savedReplies(token, id)).toBe(before + 1);
  await expect(page.getByRole("button", { name: "傳送" })).toBeVisible(); // 這一輪收完了
  await expectNoSaveNotice(page);
}

/** 存檔裡，上一則沒有記著它的那幾則。 */
async function unlinked(token: string, id: string): Promise<string[]> {
  const saved = await savedMessages(token, id);
  const children = new Map(saved.map((message) => [message.id, message.childrenIds ?? []]));
  return saved.filter((message) => message.parentId && !children.get(message.parentId)?.includes(message.id)).map((message) => message.id);
}

test("心跳是最後寫的，才打開網頁：說的第一句存得進去", async ({ page }, info) => {
  const id = "live-beat-a";
  const { email, token } = await heartbeatChat("live-beat", "LiveBeat", id, "心跳乙");
  await awakenSoulOf("LiveBeat", { sessionId: id });
  await waitForFinished(token, id);
  expect(await unlinked(token, id)).toHaveLength(2); // 心跳寫的兩則：這條測試要的情形
  await loginInBrowser(page, email, PASSWORD);
  await clickChatInList(page, "心跳乙");
  await page.waitForLoadState("networkidle");
  await sayAndSave(page, token, id, "心跳之後才打開網頁，說的第一句");
  expect(await unlinked(token, id)).toEqual([]);
  await shot(page, info, "said");
});

test("開著時心跳來過、再說一句：換一個視窗說的第一句也存得進去", async ({ browser }, info) => {
  const id = "live-later-a";
  const { email, token } = await heartbeatChat("live-later", "LiveLater", id, "心跳丙");
  const contexts = [
    await browser.newContext({ baseURL: WEB_ORIGIN, locale: "zh-TW" }),
    await browser.newContext({ baseURL: WEB_ORIGIN, locale: "zh-TW" }),
  ];
  try {
    const [first, other] = [await contexts[0].newPage(), await contexts[1].newPage()];
    await loginInBrowser(first, email, PASSWORD);
    await clickChatInList(first, "心跳丙");
    await first.waitForLoadState("networkidle");
    await awakenSoulOf("LiveLater", { sessionId: id });
    await waitForFinished(token, id);
    await expect(inChat(first, FAKE_TEXT_REPLY).first()).toBeVisible(); // 畫面自己跟上了
    await sayAndSave(first, token, id, "開著時心跳來過，再說一句");

    // 剛結束的串流十分鐘後就查不到了：這裡直接回查不到，網頁不會因為它先去讀存檔
    await other.route("**/stream/state", async (route) => route.fulfill({ response: await route.fetch(), json: { state: null } }));
    await loginInBrowser(other, email, PASSWORD);
    await clickChatInList(other, "心跳丙");
    await other.waitForLoadState("networkidle");
    await sayAndSave(other, token, id, "換一個視窗，說的第一句");
    expect(await unlinked(token, id)).toEqual([]);
    await shot(other, info, "other-window");
  } finally {
    for (const context of contexts) await context.close();
  }
});
