import path from "node:path";
import { DatabaseSync } from "node:sqlite";
import { expect, test, type Locator, type Page, type TestInfo } from "@playwright/test";
import { newSoulAccount, PASSWORD, row, seedChats, setTabVisibility, SNAPSHOT_URL } from "./lib/activity";
import { adminLogin, createProject, createSoul, savedMessages, setChatHome, setSlidingWindow } from "./lib/api";
import { ENV_SANDBOX_ROOT, WEB_ORIGIN } from "./lib/constants";
import { modelCalls, resetRecorders } from "./lib/control";
import {
  answered, asked, distanceToBottom, longHistory, overList, scrollTop, scrollUpSlowly, topSpot, trackSpot, visibleSpots, wheelUntil,
} from "./lib/history";
import { clickChatInList, composer, expectNoSaveNotice, loginInBrowser, sendMessage, shot } from "./lib/ui";

// 家對話剪掉的部分往上滑還看得到（ADR-0302 修訂 2026-12-26）：只在畫面上，不存檔、不送給模型；
// 剪的那一刻和往上載入時，正在看的那一則不會動。

const TEXT_ONLY_NOTE = "從這裡往上只留下文字，圖片和工具步驟當時沒有存";
const NOTHING_LEFT_NOTE = "這則只有圖片、附件或工具步驟，當時沒有存下來";
const EARLIER_URL = /\/v1\/ui\/sessions\/([^/]+)\/earlier-messages/;
/** 量「不會動」時看多久：換上剪過的內容、往上多一頁，都在這段時間裡發生。 */
const WATCH_MS = 3_000;
/** 60 格裡最多幾格偏掉：好的時候是 0；高度晚一格才補正的話，原本那段就會有 12 格。 */
const MAX_OFF = 2;

let adminToken = "";

test.beforeAll(async () => {
  adminToken = await adminLogin();
});

test.beforeEach(async () => {
  await resetRecorders();
});

test.afterEach(async () => {
  await setSlidingWindow(adminToken, { enabled: false });
});

interface Home {
  soul: string;
  chat: string;
  token: string;
}

interface HomeOptions {
  soul?: string;
  /** 用管理員的帳號：專案只有它能登記在沙盒的資料夾。 */
  asAdmin?: boolean;
}

/** 一個新帳號、它的靈魂、一段很長的家對話，登入後開著。 */
async function openLongHome(page: Page, name: string, rounds: number, options: Parameters<typeof longHistory>[2] & HomeOptions = {}): Promise<Home> {
  const soul = options.soul ?? `History${name}`;
  const chat = `history-${name.toLowerCase()}`;
  if (options.asAdmin) await createSoul(adminToken, soul);
  const { email, token } = options.asAdmin ? { email: undefined, token: adminToken } : await newSoulAccount(adminToken, chat, [soul]);
  await seedChats(token, [{ id: chat, title: `${name} 的家`, agentId: soul, updatedAt: 1, messages: longHistory(name, rounds, options) }]);
  await setChatHome(token, chat, soul);
  await loginInBrowser(page, email, email && PASSWORD);
  await openHome(page, soul);
  await expect(page.getByText(answered(name, rounds))).toBeVisible();
  return { soul, chat, token };
}

async function openHome(page: Page, soul: string): Promise<void> {
  await row(page, new RegExp(`^${soul}，家對話：`)).getByText(soul).click();
}

/** 送一則夠長的（占用要過 1% 才會剪），等後端把家對話剪到剩 `keep` 輪；回傳剪掉之後的第一則的記號。 */
async function sendAndTrim(page: Page, { chat, token }: Home, mark: string, keep: number): Promise<string> {
  const [oldest] = await savedMessages(token, chat);
  await setSlidingWindow(adminToken, {
    enabled: true, trigger_pct: 1, target_floor_pct: 0, summary_budget_pct: 0, min_keep_pairs: keep,
  });
  await sendMessage(page, `${mark} ${"字".repeat(1_500)}`);
  await expect.poll(async () => (await savedMessages(token, chat)).some(({ id }) => id === oldest.id)).toBe(false);
  await setSlidingWindow(adminToken, { enabled: false });
  await composer(page).waitFor();
  return (await savedMessages(token, chat))[0].content!.match(/〔[^〕]+〕/)![0];
}

/** 縮成手機寬度會換版面、整頁重新掛上，對話清單的抽屜也會打開。 */
async function toPhoneWidth(page: Page): Promise<void> {
  await page.setViewportSize({ width: 375, height: 812 });
  await expect(page.getByRole("dialog")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).toHaveCount(0);
}

/** 換回電腦寬度也會整頁重新掛上，清單先停在最頂端、過一下才捲到最後一則：側欄回來了、`mark` 那則在畫面裡，才算換好。 */
async function toDesktopWidth(page: Page, mark: string): Promise<void> {
  await page.setViewportSize({ width: 1280, height: 720 });
  await expect(page.getByRole("button", { name: "無痕對話" })).toBeVisible();
  await expect(messageWith(page, mark)).toBeInViewport();
}

/** 切回這個分頁：畫面重讀對話，換上剪過的內容。 */
async function comeBack(page: Page): Promise<void> {
  const reread = page.waitForResponse(SNAPSHOT_URL);
  await setTabVisibility(page, "hidden");
  await setTabVisibility(page, "visible");
  await reread;
}

const retryButton = (page: Page): Locator => page.getByRole("button", { name: "較早的訊息沒有拿到。 再試一次" });
const divider = (page: Page): Locator => page.getByRole("separator", { name: /^這條線以上整理過了/ });
const messageWith = (page: Page, mark: string): Locator => page.locator("[data-item-index]").filter({ hasText: mark });

/** 這段對話往上拿了哪幾頁（問的是哪一則之前、回什麼）。 */
function earlierPages(page: Page, chat: string): string[] {
  const asks: string[] = [];
  page.on("response", (response) => {
    const { pathname, searchParams } = new URL(response.url());
    if (EARLIER_URL.exec(pathname)?.[1] === chat) asks.push(`${searchParams.get("before")} ${response.status()}`);
  });
  return asks;
}

/** 由新到舊的記號：`from` 輪到 `to` 輪。 */
function marksBack(name: string, from: number, to: number): string[] {
  return Array.from({ length: from - to + 1 }, (_, i) => from - i).flatMap((n) => [answered(name, n), asked(name, n)]);
}

const marked = (marks: string[]): string[] => marks.filter((mark) => mark.startsWith("〔"));

const toTheTop = (page: Page) => wheelUntil(page, async () => (await scrollTop(page)) <= 0);

test("剪過之後往上滑看得到圖片與工具步驟，只能看；再送一則不會帶到；重新整理後還在", async ({ page }, info) => {
  const home = await openLongHome(page, "Whole", 40, { withImage: [20], withFile: [19], withSteps: [20] });
  const first = await sendAndTrim(page, home, "〔剪一次〕", 5);
  expect(first).toBe(asked("Whole", 37));
  const [before] = (await modelCalls()).filter((call) => call.lastText.includes("〔剪一次〕"));
  expect(before.allText).toContain(asked("Whole", 20)); // 剪之前模型讀得到，下面的「沒有」才算數
  await comeBack(page);

  // 一路往上：每一則都在、先後對，沒有少也沒有重複
  const upTo20 = await wheelUntil(page, async () => (await visibleSpots(page)).some(({ mark }) => mark === asked("Whole", 20)));
  const picture = messageWith(page, asked("Whole", 20)).getByAltText("Uploaded");
  await expect.poll(() => picture.evaluate((image) => (image as HTMLImageElement).naturalWidth)).toBe(640);
  const reply = messageWith(page, answered("Whole", 20));
  await expect(reply.getByRole("button", { name: /已調用：read/ })).toBeVisible();
  await expect(reply.getByTitle("複製", { exact: true })).toHaveCount(1);
  for (const title of ["編輯", "重新產生"]) await expect(reply.getByTitle(title, { exact: true })).toHaveCount(0);
  await reply.evaluate((element) => element.scrollIntoView({ block: "end" }));
  await shot(page, info, "picture-and-steps");
  const withFile = messageWith(page, asked("Whole", 19)); // 上傳的檔：檔名與大小都還在
  await wheelUntil(page, async () => (await visibleSpots(page)).some(({ mark }) => mark === asked("Whole", 19)));
  await withFile.evaluate((element) => element.scrollIntoView({ block: "center" }));
  for (const words of ["合約 19.pdf", "2.0 KB"]) await expect(withFile.getByText(words, { exact: true })).toBeInViewport();
  await shot(page, info, "uploaded-file");
  const rest = await wheelUntil(page, async () => (await visibleSpots(page)).some(({ mark }) => mark === asked("Whole", 1)));
  expect(marked([...new Set([...upTo20, ...rest])])).toEqual(["〔剪一次〕", ...marksBack("Whole", 40, 1)]);

  // 再送一則：模型收到的只有還在對話裡的，存檔也一樣
  const calls = (await modelCalls()).length;
  await sendMessage(page, "〔再送〕 接著昨天的");
  await expect.poll(async () => (await modelCalls()).length).toBeGreaterThan(calls);
  const sent = (await modelCalls()).slice(calls).map((call) => call.allText).join("\n");
  expect(sent).toContain(asked("Whole", 37));
  for (const gone of [asked("Whole", 36), answered("Whole", 20), "data:image/png", "第 20 輪讀到的筆記"]) expect(sent).not.toContain(gone);
  await expect.poll(() => distanceToBottom(page)).toBeLessThanOrEqual(1); // 送出就回到最底
  await expectNoSaveNotice(page);
  await expect.poll(async () => (await savedMessages(home.token, home.chat)).some(({ content }) => content?.includes("〔再送〕"))).toBe(true);
  expect((await savedMessages(home.token, home.chat))[0].content).toContain(asked("Whole", 37));

  await page.reload();
  await composer(page).waitFor();
  await openHome(page, home.soul);
  await wheelUntil(page, async () => (await divider(page).count()) > 0);
  await expect(divider(page)).toHaveAccessibleName(`這條線以上整理過了，${home.soul}要細節會自己翻 · 線以上只能看`);
  await divider(page).evaluate((element) => element.scrollIntoView({ block: "center" }));
  await shot(page, info, "divider");
  await wheelUntil(page, async () => (await visibleSpots(page)).some(({ mark }) => mark === asked("Whole", 20)));
  await expect(picture).toBeVisible();
});

test("開著的對話剛好被剪：停在最底、看留下的、看剪掉的，正在看的那則都不動", async ({ page }) => {
  const home = await openLongHome(page, "Moment", 40);

  await sendAndTrim(page, home, "〔第一次〕", 8);
  const bottom = await topSpot(page);
  const atBottom = trackSpot(page, bottom.mark, WATCH_MS);
  await comeBack(page);
  expect(await atBottom).toEqual([bottom.y]);
  expect(await distanceToBottom(page)).toBeLessThanOrEqual(1);

  // 新的第一則在畫面中間：換上之後它的上面多一條細線，字的位置不變
  const kept = await sendAndTrim(page, home, "〔第二次〕", 8);
  await wheelUntil(page, async () => (await visibleSpots(page)).some(({ mark, y }) => mark === kept && y > 100), -60);
  await page.waitForTimeout(500);
  await expect(messageWith(page, kept).locator("xpath=preceding-sibling::*[1]").getByTitle("編輯")).toHaveCount(1);
  const [place] = (await visibleSpots(page)).filter(({ mark }) => mark === kept);
  const atKept = trackSpot(page, kept, WATCH_MS);
  await comeBack(page);
  expect(await atKept).toEqual([place.y]);
  const line = (await divider(page).boundingBox())!;
  expect(line.y + line.height).toBeLessThanOrEqual((await messageWith(page, kept).boundingBox())!.y);

  // 正在看的那一則被剪掉：還在原位，只是不能改了
  const leaving = kept;
  await sendAndTrim(page, home, "〔第三次〕", 8);
  await wheelUntil(page, async () => (await topSpot(page)).mark === leaving, -60);
  await page.waitForTimeout(500);
  await expect(messageWith(page, leaving).getByTitle("編輯")).toHaveCount(1);
  const left = await topSpot(page);
  const atLeaving = trackSpot(page, leaving, WATCH_MS);
  await comeBack(page);
  expect(await atLeaving).toEqual([left.y]);
  await expect(messageWith(page, leaving).getByTitle("編輯")).toHaveCount(0);

  // 剪了三次，往上一則都不少
  await wheelUntil(page, async () => (await distanceToBottom(page)) <= 1, 1500);
  const seen = await wheelUntil(page, async () => (await visibleSpots(page)).some(({ mark }) => mark === asked("Moment", 1)));
  expect(marked(seen)).toEqual(["〔第三次〕", "〔第二次〕", "〔第一次〕", ...marksBack("Moment", 40, 1)]);
  await expectNoSaveNotice(page);
});

test("慢慢往上滑過載入的地方，不比原本那段更會跳；滑到頂端等下一頁時也不動", async ({ page }) => {
  const home = await openLongHome(page, "Slow", 60, { withImage: [35, 50], withSteps: [30, 45] });
  const pages = earlierPages(page, home.chat);
  await page.waitForTimeout(500);
  await overList(page);
  const before = await scrollUpSlowly(page, 60);
  expect(before.notches).toBe(60);
  expect(before.off.length, JSON.stringify(before.off)).toBeLessThanOrEqual(MAX_OFF);

  await sendAndTrim(page, home, "〔剪一次〕", 3);
  pages.length = 0;
  await page.reload();
  await composer(page).waitFor();
  await openHome(page, home.soul);
  await expect(messageWith(page, "〔剪一次〕")).toBeVisible();
  await page.waitForTimeout(500);
  await overList(page);
  // 兩個 60 格：細線、圖片、步驟，和一頁一頁接上的地方都經過
  for (let part = 0; part < 2; part += 1) {
    const after = await scrollUpSlowly(page, 60);
    expect(after.notches).toBe(60);
    expect(after.off.length, JSON.stringify(after.off)).toBeLessThanOrEqual(before.off.length);
  }
  expect(pages.length).toBeGreaterThan(1);

  // 一口氣滑到頂端，下一頁還沒回來：回來之後正在看的那則還在原位
  await page.route(EARLIER_URL, async (route) => {
    await new Promise((resolve) => setTimeout(resolve, 1_000));
    await route.continue();
  });
  const asks = pages.length;
  await toTheTop(page);
  const waiting = await topSpot(page);
  const tracked = trackSpot(page, waiting.mark, WATCH_MS);
  await expect.poll(() => pages.length).toBeGreaterThan(asks);
  expect(await tracked).toEqual([waiting.y]);
  expect(await scrollTop(page)).toBeGreaterThan(0); // 上面真的多了一頁
});

test("分頁放著、中間剪了好幾次：回來停在最底，往上一則都不少", async ({ page, browser }) => {
  const home = await openLongHome(page, "Away", 30);
  await sendAndTrim(page, home, "〔離開前〕", 6);
  await comeBack(page);
  await wheelUntil(page, async () => (await visibleSpots(page)).some(({ mark }) => mark === asked("Away", 20)));
  await setTabVisibility(page, "hidden");
  await page.context().setOffline(true);

  const elsewhere = await browser.newContext({ baseURL: WEB_ORIGIN, locale: "zh-TW" });
  try {
    const other = await elsewhere.newPage();
    await loginInBrowser(other, `activity-${home.chat}@touka.io`, PASSWORD);
    await openHome(other, home.soul);
    await expect(messageWith(other, "〔離開前〕")).toBeVisible();
    // 剪到留下的全是這一頁沒看過的：「新的第一則」畫面上沒有
    for (const n of [1, 2, 3, 4]) await sendAndTrim(other, home, `〔別處${n}〕`, 2);
  } finally {
    await elsewhere.close();
  }

  const reread = page.waitForResponse(SNAPSHOT_URL);
  await page.context().setOffline(false);
  await setTabVisibility(page, "visible");
  await reread;
  await expect(messageWith(page, "〔別處4〕")).toBeVisible();
  await expect.poll(() => distanceToBottom(page)).toBeLessThanOrEqual(1);
  const seen = await wheelUntil(page, async () => (await visibleSpots(page)).some(({ mark }) => mark === asked("Away", 1)));
  expect(marked(seen)).toEqual(["〔別處4〕", "〔別處3〕", "〔別處2〕", "〔別處1〕", "〔離開前〕", ...marksBack("Away", 30, 1)]);
});

test("一般對話不往上問，橫幅照舊跟著捲；從那裡換到家，往上滑不會差一截", async ({ page }) => {
  const home = await openLongHome(page, "Plain", 30, { asAdmin: true });
  await sendAndTrim(page, home, "〔剪一次〕", 5);
  const project = "history-plain-project";
  await createProject(home.token, project, "有橫幅的專案");
  await seedChats(home.token, [{ id: "history-plain-chat", title: "一般對話", agentId: home.soul, projectId: project, updatedAt: 2, messages: longHistory("一般", 20) }]);
  await page.reload();
  await composer(page).waitFor();

  const pages = earlierPages(page, "history-plain-chat");
  await clickChatInList(page, "一般對話");
  await expect(messageWith(page, answered("一般", 20))).toBeVisible();
  await toTheTop(page);
  const list = page.locator("[data-virtuoso-scroller]");
  const banner = list.getByText(/目前對話已關聯專案/).locator("xpath=..");
  const [top, box] = [(await list.boundingBox())!, (await banner.boundingBox())!];
  expect(Math.round(box.y - top.y)).toBe(0);
  expect(await topSpot(page)).toEqual({ mark: asked("一般", 1), y: Math.round(box.height) + 16 });
  expect(pages).toEqual([]);

  await openHome(page, home.soul);
  await expect(messageWith(page, "〔剪一次〕")).toBeVisible();
  await expect.poll(() => distanceToBottom(page)).toBeLessThanOrEqual(1);
  await overList(page);
  expect((await scrollUpSlowly(page, 40)).off).toEqual([]);
  await wheelUntil(page, async () => (await visibleSpots(page)).some(({ mark }) => mark === asked("Plain", 1)));
  await toTheTop(page);
  expect(await topSpot(page)).toEqual({ mark: asked("Plain", 1), y: 0 });
});

test("拿不到較早的：說出來、可以再試；按了之後接上去，位置不變", async ({ page }, info) => {
  const home = await openLongHome(page, "Retry", 30);
  await sendAndTrim(page, home, "〔剪一次〕", 5);
  let broken = true;
  await page.route(EARLIER_URL, (route) => (broken ? route.fulfill({ status: 503, body: "{}" }) : route.continue()));
  await page.reload();
  await composer(page).waitFor();
  await openHome(page, home.soul);
  await expect(messageWith(page, "〔剪一次〕")).toBeVisible();
  await toTheTop(page);
  const retry = retryButton(page);
  await expect(retry).toBeVisible();
  await expect(page.getByRole("status").filter({ hasText: "較早的訊息沒有拿到。" })).toHaveCount(1);
  await shot(page, info, "failed");

  broken = false;
  const place = await topSpot(page);
  expect(place.mark).toBe(asked("Retry", 27));
  const tracked = trackSpot(page, place.mark, WATCH_MS);
  await retry.click();
  await expect(retry).toHaveCount(0);
  await expect(page.locator("[data-virtuoso-scroller]")).toBeFocused(); // 按鈕不見了，焦點留在清單
  await expect(page.getByRole("status").filter({ hasText: "已經往上載入 30 則較早的訊息" })).toHaveCount(1);
  expect(await tracked).toEqual([place.y]);
  await wheelUntil(page, async () => (await visibleSpots(page)).some(({ mark }) => mark === asked("Retry", 1)));

  // 手機寬度：最上面那則整個露出來，也不擋「跳至底部」
  broken = true;
  await page.reload();
  await composer(page).waitFor();
  await openHome(page, home.soul);
  await expect(messageWith(page, "〔剪一次〕")).toBeVisible();
  await toPhoneWidth(page);
  await expect(messageWith(page, "〔剪一次〕")).toBeVisible();
  await toTheTop(page);
  await expect(retry).toBeInViewport({ ratio: 1 });
  await shot(page, info, "failed-phone");
  expect(await topSpot(page)).toEqual({ mark: asked("Retry", 27), y: 0 });
  const [button, first, down] = await Promise.all(
    [retry, messageWith(page, asked("Retry", 27)), page.getByTitle("跳至底部")].map(async (each) => (await each.boundingBox())!),
  );
  expect(button.y).toBeGreaterThanOrEqual(first.y + first.height);
  expect(button.y + button.height).toBeLessThanOrEqual(down.y);
  broken = false;
  await retry.click();
  await expect(retry).toHaveCount(0);
  await expect(page.getByRole("status").filter({ hasText: "已經往上載入 30 則較早的訊息" })).toHaveCount(1);
});

test("改過視窗寬度、機器很慢：往上多一頁時，正在看的那則也不動", async ({ page }) => {
  const home = await openLongHome(page, "Resize", 30);
  await sendAndTrim(page, home, "〔剪一次〕", 5);
  await page.reload();
  await composer(page).waitFor();
  await openHome(page, home.soul);
  const devtools = await page.context().newCDPSession(page);
  await devtools.send("Emulation.setCPUThrottlingRate", { rate: 6 });
  let broken = true;
  await page.route(EARLIER_URL, (route) => (broken ? route.fulfill({ status: 503, body: "{}" }) : route.continue()));
  for (let round = 0; round < 3; round += 1) {
    broken = true;
    await toPhoneWidth(page); // 整頁重新掛上，拿過的那一頁也清掉
    await expect(messageWith(page, "〔剪一次〕")).toBeVisible();
    await toTheTop(page);
    await toDesktopWidth(page, "〔剪一次〕");
    await toTheTop(page);
    const place = await topSpot(page);
    expect(place.mark).toBe(asked("Resize", 27));
    const tracked = trackSpot(page, place.mark, WATCH_MS);
    broken = false;
    await retryButton(page).click();
    expect(await tracked).toEqual([place.y]);
    expect(await scrollTop(page)).toBeGreaterThan(0); // 上面真的多了一頁
  }
});

test("對剪掉的那則按讚：存得進去，重新整理後往上滑還在", async ({ page }) => {
  const home = await openLongHome(page, "Like", 30);
  await sendAndTrim(page, home, "〔剪一次〕", 5);
  await page.reload();
  const reply = messageWith(page, answered("Like", 20));
  const like = reply.getByRole("button", { name: "讚", exact: true });
  const lookBack = async (): Promise<void> => {
    await composer(page).waitFor();
    await openHome(page, home.soul);
    await wheelUntil(page, async () => (await reply.count()) > 0);
    await expect(reply.getByTitle("編輯")).toHaveCount(0);
  };
  await lookBack();
  await expect(like).toHaveAttribute("aria-pressed", "false");
  const saved = page.waitForResponse((response) => response.url().includes("/feedback/submit"));
  await like.click();
  expect((await saved).status()).toBe(200);

  await page.reload();
  await lookBack();
  await expect(like).toHaveAttribute("aria-pressed", "true");
});

/** 以前的版本剪的：只有角色與文字，沒有上一則。這版不會再寫出這種資料，所以直接改沙盒的舊對話庫。 */
function keepOnlyText(soul: string, ids: string[], empty: string): void {
  const root = process.env[ENV_SANDBOX_ROOT];
  if (!root) throw new Error(`${ENV_SANDBOX_ROOT} is not set`);
  const db = new DatabaseSync(path.join(root, "legacy", soul, "legacy_history.db"), { timeout: 5_000 });
  try {
    const strip = db.prepare("UPDATE messages SET metadata = '{}', parent_id = NULL WHERE id = ?");
    for (const id of ids) expect(strip.run(id).changes).toBe(1);
    expect(db.prepare("UPDATE messages SET content = '' WHERE id = ?").run(empty).changes).toBe(1);
  } finally {
    db.close();
  }
}

test("以前只存文字的：交界寫清楚，只有圖片的那則說明沒存下來，不畫空泡泡", async ({ page }, info) => {
  const home = await openLongHome(page, "Text", 24, { withImage: [10], withSteps: [12] });
  await sendAndTrim(page, home, "〔剪一次〕", 5);
  const old = Array.from({ length: 12 }, (_, i) => i + 1).flatMap((n) => [`Text-q${n}`, `Text-a${n}`]);
  keepOnlyText(home.soul, old, "Text-q10");
  await page.reload();
  await composer(page).waitFor();
  await openHome(page, home.soul);

  // 交界只寫一次：12 輪以前的只剩文字，13 輪以後的都還在
  const seen = await wheelUntil(page, async () => (await page.getByText(TEXT_ONLY_NOTE).count()) > 0);
  await expect(messageWith(page, answered("Text", 12)).getByText(TEXT_ONLY_NOTE)).toBeVisible();
  await shot(page, info, "text-only-starts");
  seen.push(...await wheelUntil(page, async () => (await visibleSpots(page)).some(({ mark }) => mark === answered("Text", 10))));
  await expect(messageWith(page, answered("Text", 11)).getByText(TEXT_ONLY_NOTE)).toHaveCount(0);
  const gone = page.locator("[data-item-index]").filter({ hasText: NOTHING_LEFT_NOTE });
  seen.push(...await wheelUntil(page, async () => (await gone.count()) > 0));
  await expect(gone).toHaveCount(1);
  await expect(gone.getByRole("button")).toHaveCount(0);
  await expect(gone).toHaveText(NOTHING_LEFT_NOTE);
  await gone.evaluate((element) => element.scrollIntoView({ block: "center" }));
  await shot(page, info, "nothing-left");
  const rest = await wheelUntil(page, async () => (await visibleSpots(page)).some(({ mark }) => mark === asked("Text", 1)));
  expect(marked([...new Set([...seen, ...rest])])).toEqual(["〔剪一次〕", ...marksBack("Text", 24, 1).filter((mark) => mark !== asked("Text", 10))]);
});

/** 細線在原有的留白裡：不碰到上面的按鈕圖示、離下一則 `below`、不超出這一列、撐滿、字沒有被切到。 */
async function expectLineFits(page: Page, info: TestInfo, step: string, below: number): Promise<void> {
  await wheelUntil(page, async () => (await divider(page).count()) > 0);
  await divider(page).evaluate((element) => element.scrollIntoView({ block: "center" }));
  await page.waitForTimeout(300);
  const fit = await divider(page).evaluate((line) => {
    const item = line.closest("[data-item-index]")!;
    const text = line.querySelector(".truncate")!;
    const [self, whole, words] = [line, item, text].map((element) => element.getBoundingClientRect());
    const icon = [...item.querySelectorAll("button svg")].at(-1)!.getBoundingClientRect(); // 圖示到按鈕邊緣是空白
    return {
      aboveIsClear: self.top >= icon.bottom,
      below: whole.bottom - self.bottom,
      insideItem: self.bottom <= whole.bottom && self.left >= whole.left && self.right <= whole.right,
      spans: self.width / whole.width,
      wordsInside: words.left >= self.left && words.right <= self.right,
      lineHeight: words.height - parseFloat(getComputedStyle(text).fontSize),
      pageScrollsSideways: document.documentElement.scrollWidth > document.documentElement.clientWidth,
    };
  });
  expect(fit).toMatchObject({ aboveIsClear: true, below, insideItem: true, wordsInside: true, pageScrollsSideways: false });
  expect(fit.spans).toBeGreaterThan(0.8);
  expect(fit.lineHeight).toBeGreaterThanOrEqual(4); // 行高和字一樣高的話，g、y 的下半截會被切掉
  await shot(page, info, step);
}

test("細線：名字很長、緊湊版面、手機寬度、深色與淺色都放得下", async ({ page }, info) => {
  const home = await openLongHome(page, "Line", 20, { soul: "AVeryLongSoulNameForThePhoneLine" });
  await sendAndTrim(page, home, "〔剪一次〕", 5);
  for (const [theme, density, below] of [["dark", "comfortable", 8], ["light", "compact", 4]] as const) {
    await page.evaluate(([mode, spacing]) => {
      window.localStorage.setItem("touka_theme_mode", mode);
      window.localStorage.setItem("touka_ui_density", spacing);
    }, [theme, density] as const);
    await page.reload();
    await composer(page).waitFor();
    await openHome(page, home.soul);
    await expect(messageWith(page, "〔剪一次〕")).toBeVisible();
    await expectLineFits(page, info, `${theme}-${density}`, below);
    await toPhoneWidth(page);
    await expect(messageWith(page, "〔剪一次〕")).toBeVisible();
    await expectLineFits(page, info, `${theme}-${density}-phone`, below);
    await toDesktopWidth(page, "〔剪一次〕");
  }
});
