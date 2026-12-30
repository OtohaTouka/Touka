import fs from "node:fs";
import path from "node:path";
import { expect, test, type Locator, type Page, type TestInfo } from "@playwright/test";
import { newSoulAccount } from "./lib/activity";
import { adminLogin, createChat, createProject, createSoul } from "./lib/api";
import { API_ORIGIN, FAKE_TEXT_REPLY, PICTURES_OUTSIDE, PICTURES_REQUEST } from "./lib/constants";
import { resetRecorders } from "./lib/control";
import { SandboxRepo } from "./lib/git";
import { distanceToBottom, longHistory, pngUrl } from "./lib/history";
import { clickChatInList, loginInBrowser, reloadAndSettle, sendMessage, shot } from "./lib/ui";

// 專案裡的圖直接給你看（ADR-0392）：回覆寫相對路徑，畫面用登入身分抓來顯示、點了放大；檔案清單也點得開。

const FOLDER = "workspace/project-pictures";
const PROJECT = "project-pictures";
const SOUL = "PictureSoul";
const SEED_EPOCH_MS = 1_790_000_000_000;
const SPACED = "renders/第 3 輪 大圖.png";
// 向量圖裡的程式與對外的圖都不能跑、不能送
const SVG = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 80" onload="fetch('${PICTURES_OUTSIDE}/onload')">
<script>fetch("${PICTURES_OUTSIDE}/script"); window.top.pictureRan = true;</script>
<image href="${PICTURES_OUTSIDE}/inner.png" width="10" height="10"/>
<circle cx="40" cy="40" r="30" fill="tomato"/><rect x="90" y="20" width="90" height="40" fill="steelblue"/></svg>`;

const png = (width: number, height: number, rgb: [number, number, number]) =>
  Buffer.from(pngUrl(width, height, rgb).split(",")[1], "base64");

let root: string;
test.beforeAll(async () => {
  const admin = await adminLogin();
  root = new SandboxRepo(FOLDER).root;
  await createProject(admin, PROJECT, "圖片專案", FOLDER);
  await createSoul(admin, SOUL, ["read"]);
});

test.beforeEach(() => {
  fs.mkdirSync(path.join(root, "renders"), { recursive: true });
  fs.writeFileSync(path.join(root, "renders", "round-3.png"), png(1200, 700, [70, 130, 180]));
  fs.writeFileSync(path.join(root, SPACED), png(320, 900, [200, 120, 60]));
  fs.writeFileSync(path.join(root, "logo.svg"), SVG);
  fs.writeFileSync(path.join(root, "notes.md"), "notes\n");
  fs.rmSync(path.join(root, "renders", "none.png"), { force: true });
});

/** 這段對話要的每一張圖，照先後。 */
function recordPictures(page: Page): { paths: string[]; outside: string[] } {
  const seen: { paths: string[]; outside: string[] } = { paths: [], outside: [] };
  page.on("request", (request) => {
    const url = new URL(request.url());
    if (url.origin === PICTURES_OUTSIDE) seen.outside.push(request.url());
    if (url.pathname.endsWith("/image") && request.method() === "GET") seen.paths.push(url.searchParams.get("path") ?? "");
  });
  return seen;
}

const drawn = (picture: Locator) => picture.evaluate((img: HTMLImageElement) => [img.naturalWidth, img.naturalHeight]);

/** 捲到才抓：把還在佔位的一張張捲進畫面，直到都有結果。 */
async function seeAll(page: Page): Promise<void> {
  const waiting = page.getByText("正在讀圖…");
  await expect.poll(async () => {
    if (await waiting.count()) await waiting.first().scrollIntoViewIfNeeded({ timeout: 1_000 }).catch(() => {}); // 剛好換成圖了
    return waiting.count();
  }).toBe(0);
}

/** 深色、淺色各一張。 */
async function lookAt(page: Page, info: TestInfo, step: string, focus?: Locator): Promise<void> {
  for (const theme of ["light", "dark"]) {
    await page.evaluate((newValue) => window.dispatchEvent(new StorageEvent("storage", { key: "touka_theme_mode", newValue })), theme);
    await expect(page.locator("html")).toHaveClass(new RegExp(`(^| )${theme}( |$)`));
    await shot(page, info, `${step}-${theme}`, focus);
  }
}

test("回覆裡的專案圖片：看得到、點了放大、改過與刪掉都說得出來", async ({ page }, info) => {
  const title = "給我看圖的對話";
  await createChat(await adminLogin(), {
    id: "project-pictures-chat", title, agentId: SOUL, projectId: PROJECT, updatedAt: SEED_EPOCH_MS, messages: { ...longHistory("圖", 8) },
  });
  await loginInBrowser(page);
  await resetRecorders();
  const seen = recordPictures(page);
  await clickChatInList(page, title);
  await sendMessage(page, PICTURES_REQUEST);

  const round = page.getByRole("img", { name: "第三輪" });
  const spaced = page.getByRole("img", { name: "有空白" });
  const logo = page.getByRole("img", { name: "標誌" });
  await expect(page.getByText("找不到這張圖（可能改名或刪掉了）")).toBeVisible();
  await expect(page.getByTitle("停止", { exact: true })).toHaveCount(0);
  await seeAll(page);
  await expect.poll(() => drawn(round)).toEqual([1200, 700]);
  await expect.poll(() => drawn(spaced)).toEqual([320, 900]);
  await expect.poll(async () => (await drawn(logo))[0]).toBeGreaterThan(0);
  // 照比例縮小
  await expect.poll(async () => Math.round((await round.boundingBox())!.height)).toBeLessThanOrEqual(366);
  const box = (await spaced.boundingBox())!;
  expect(Math.abs(box.width / box.height - 320 / 900)).toBeLessThan(0.02);
  await expect.poll(async () => (await logo.boundingBox())!.width).toBeGreaterThan(400); // 只寫比例的向量圖不會縮成一小張
  // 向量圖的程式沒有跑、裡外都沒有對外抓；外部圖片照舊不載入
  expect(await page.evaluate(() => (window as unknown as { pictureRan?: boolean }).pictureRan)).toBeUndefined();
  await expect(page.getByText("外部圖片（未載入）")).toBeVisible();
  expect(seen.outside).toEqual([]);
  await lookAt(page, info, "reply", round);
  const misplaced = page.getByText("這裡顯示不出這張圖；專案裡的圖，路徑要從專案資料夾寫起（例如 renders/a.png）");
  await expect(misplaced).toBeVisible();
  await expect(page.getByText("/app/workspace/project-pictures/logo.svg", { exact: true })).toBeVisible();
  await lookAt(page, info, "reply-end", misplaced);

  // 放大：Esc 關掉，焦點回到那張圖
  await round.click();
  const dialog = page.getByRole("dialog", { name: "round-3.png" });
  await expect.poll(() => drawn(dialog.getByRole("img"))).toEqual([1200, 700]);
  await lookAt(page, info, "enlarged");
  await dialog.getByRole("button", { name: "原尺寸" }).click();
  await expect.poll(async () => (await dialog.getByRole("img").boundingBox())!.width).toBe(1200);
  const saving = page.waitForEvent("download");
  await dialog.getByRole("button", { name: "存檔" }).click();
  const saved = await saving;
  expect(saved.suggestedFilename()).toBe("round-3.png");
  expect(fs.readFileSync(await saved.path()).equals(fs.readFileSync(path.join(root, "renders", "round-3.png")))).toBe(true);
  await page.keyboard.press("Escape");
  await expect(dialog).toHaveCount(0);
  await expect(page.getByRole("button", { name: "第三輪" })).toBeFocused();

  // 重新整理：圖還在
  await reloadAndSettle(page);
  await seeAll(page);
  await expect.poll(() => drawn(round)).toEqual([1200, 700]);

  // 檔案改過、還沒畫好的畫好了、有一張刪掉：靈魂下一輪做完就跟上
  const file = path.join(root, "renders", "round-3.png");
  fs.writeFileSync(file, png(600, 300, [90, 160, 90]));
  const later = new Date((await page.evaluate(() => Date.now())) + 60_000);
  fs.utimesSync(file, later, later);
  fs.writeFileSync(path.join(root, "renders", "none.png"), png(300, 200, [150, 90, 160]));
  fs.rmSync(path.join(root, "logo.svg"));
  await sendMessage(page, "再來一輪");
  await expect(page.getByText(FAKE_TEXT_REPLY).last()).toBeVisible();
  await expect(page.getByTitle("停止")).toHaveCount(0); // 做完才往上捲：還在跑時清單會捲回最下面，上面的圖就先收起來
  // 做完之後圖重抓一次，那一則變矮，清單會把它拆掉重掛：捲到一半元素不見就再捲，換好了才往下看
  await expect(async () => {
    await round.scrollIntoViewIfNeeded({ timeout: 2_000 });
    await expect(round).toHaveJSProperty("naturalWidth", 600, { timeout: 2_000 });
    await expect(page.getByText("logo.svg", { exact: true })).toBeVisible({ timeout: 2_000 });
  }).toPass({ timeout: 30_000 });
  await expect.poll(() => drawn(round)).toEqual([600, 300]);
  await expect(page.getByText("之後改過").first()).toBeVisible();
  await shot(page, info, "changed", round);
  await expect(page.getByText("logo.svg", { exact: true })).toBeVisible();
  await page.getByText("外部圖片（未載入）").scrollIntoViewIfNeeded(); // 剛才在畫面外的，捲到才再問一次
  await expect.poll(() => drawn(page.getByRole("img", { name: "還沒畫好" }))).toEqual([300, 200]);
  expect(seen.outside).toEqual([]);

  // 手機寬度：圖不超出畫面，沒有橫向捲動
  await page.setViewportSize({ width: 375, height: 812 });
  await expect(page.getByRole("dialog")).toBeVisible(); // 對話清單的抽屜
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await round.scrollIntoViewIfNeeded();
  await expect.poll(async () => { const at = (await round.boundingBox())!; return at.x >= 0 && at.x + at.width <= 375; }).toBe(true);
  await shot(page, info, "phone", round);
});

test("打開對話時最後一則有圖：圖載入後，底部還在畫面上", async ({ page }) => {
  const title = "停在底部的對話";
  const history = longHistory("底", 8);
  history.messages[history.currentId!].content = "做好了：\n\n![最後一張](renders/round-3.png)\n\n結尾的一句";
  await createChat(await adminLogin(), {
    id: "project-pictures-bottom", title, agentId: SOUL, projectId: PROJECT, updatedAt: SEED_EPOCH_MS, messages: { ...history },
  });
  await page.setViewportSize({ width: 1280, height: 1000 }); // 最後一則整個放得下
  await loginInBrowser(page);
  await clickChatInList(page, title);
  await expect.poll(() => drawn(page.getByRole("img", { name: "最後一張" }))).toEqual([1200, 700]);
  await reloadAndSettle(page);
  await expect.poll(() => drawn(page.getByRole("img", { name: "最後一張" }))).toEqual([1200, 700]);
  await expect(page.getByText("結尾的一句")).toBeInViewport();
  await expect.poll(() => distanceToBottom(page)).toBeLessThanOrEqual(2);
});

test("晚一點才接回的回覆：步驟裡剛畫好的圖不標「之後改過」，真的又改過的照標", async ({ page }, info) => {
  const title = "晚一點才接回的對話";
  const soul = "PictureLateSoul"; // 清單上一個靈魂只先列 5 段，這一段不佔同一組的位置
  const history = longHistory("接", 2);
  const reply = history.messages[history.currentId!];
  const drawnAt = Math.floor(fs.statSync(path.join(root, "renders", "round-3.png")).mtimeMs);
  reply.content = `畫好了：\n\n![第三輪](renders/round-3.png)\n\n![有空白](<${SPACED}>)`;
  reply.timestamp = drawnAt - 60_000; // 接回的回覆，存的是那一輪開始的時間（ADR-0364）
  reply.steps = [{ id: "drew", tool: "execute_command", args: {}, status: "success", finishedAt: drawnAt + 1_000 }];
  const later = new Date(drawnAt + 60_000);
  fs.utimesSync(path.join(root, SPACED), later, later);
  const admin = await adminLogin();
  await createSoul(admin, soul, ["read"]);
  await createChat(admin, {
    id: "project-pictures-late", title, agentId: soul, projectId: PROJECT, updatedAt: SEED_EPOCH_MS, messages: { ...history },
  });
  await loginInBrowser(page);
  await clickChatInList(page, title);
  await seeAll(page);
  await expect.poll(() => drawn(page.getByRole("img", { name: "第三輪" }))).toEqual([1200, 700]);
  await expect.poll(() => drawn(page.getByRole("img", { name: "有空白" }))).toEqual([320, 900]);
  await expect(page.getByText("之後改過")).toHaveCount(1);
  await shot(page, info, "late", page.getByText("之後改過"));
});

test("上次沒畫完的向量圖：不會自己又畫一次，按了才畫", async ({ page }, info) => {
  const title = "沒畫完的對話";
  const history = longHistory("停", 2);
  history.messages[history.currentId!].content = "畫好了：\n\n![標誌](logo.svg)\n\n![第三輪](renders/round-3.png)";
  await createChat(await adminLogin(), {
    id: "project-pictures-stalled", title, agentId: SOUL, projectId: PROJECT, updatedAt: SEED_EPOCH_MS, messages: { ...history },
  });
  await loginInBrowser(page);
  // 分頁在畫這張圖的時候停住、只能關掉，留下來的就是這個記號
  const mark = `touka_picture_drawing:/v1/ui/projects/${PROJECT}/image?path=logo.svg`;
  await page.evaluate((key) => window.localStorage.setItem(key, "true"), mark);
  await clickChatInList(page, title);
  const note = page.getByText("這張圖上次沒有畫完，可能會讓網頁停住");
  const logo = page.getByRole("img", { name: "標誌" });
  await expect(note).toBeVisible();
  await reloadAndSettle(page);
  await seeAll(page); // 捲到才抓：重新整理後這張可能在畫面上方外面
  await expect(note).toBeVisible();
  await expect(logo).toHaveCount(0);
  await expect.poll(() => drawn(page.getByRole("img", { name: "第三輪" }))).toEqual([1200, 700]); // 別張照常
  await shot(page, info, "stalled", note);

  await page.getByRole("button", { name: "再試一次" }).click();
  await expect.poll(async () => (await drawn(logo))[0]).toBeGreaterThan(0);
  await expect.poll(() => page.evaluate((key) => window.localStorage.getItem(key), mark)).toBeNull();
  await reloadAndSettle(page);
  await seeAll(page);
  await expect.poll(async () => (await drawn(logo))[0]).toBeGreaterThan(0);
  await expect(note).toHaveCount(0);
});

test("寫的時候只抓一次：串流到寫完，同一張圖沒有重抓整張", async ({ page }) => {
  const title = "只抓一次的對話";
  await createChat(await adminLogin(), { id: "project-pictures-once", title, agentId: SOUL, projectId: PROJECT, updatedAt: SEED_EPOCH_MS });
  await loginInBrowser(page);
  const bodies: string[] = [];
  page.on("response", (response) => {
    const url = new URL(response.url());
    if (url.pathname.endsWith("/image") && response.status() === 200) bodies.push(url.searchParams.get("path") ?? "");
  });
  await clickChatInList(page, title);
  await sendMessage(page, PICTURES_REQUEST);
  await expect(page.getByTitle("停止", { exact: true })).toHaveCount(0);
  await seeAll(page);
  for (const name of ["第三輪", "有空白", "標誌"]) {
    await expect.poll(async () => (await drawn(page.getByRole("img", { name })))[0]).toBeGreaterThan(0);
  }
  await page.waitForLoadState("networkidle");
  for (const file of ["renders/round-3.png", SPACED, "logo.svg"]) expect(bodies.filter((one) => one === file)).toHaveLength(1);
});

test("檔案清單點圖開同一個放大畫面；手機上側欄不會跟著關；別的帳號拿不到", async ({ page, request }, info) => {
  const title = "看檔案清單的對話";
  await createChat(await adminLogin(), { id: "project-pictures-files", title, agentId: SOUL, projectId: PROJECT, updatedAt: SEED_EPOCH_MS });
  await loginInBrowser(page);
  await clickChatInList(page, title);
  await page.getByRole("button", { name: "工具面板" }).click();
  await page.getByRole("button", { name: "PROJECT" }).click();
  await page.getByRole("button", { name: "renders", exact: true }).click();
  await expect(page.getByText("notes.md")).toBeVisible();
  await expect(page.getByRole("button", { name: "notes.md" })).toHaveCount(0);
  await page.getByRole("button", { name: "第 3 輪 大圖.png" }).click();
  const dialog = page.getByRole("dialog", { name: "第 3 輪 大圖.png" });
  await expect.poll(() => drawn(dialog.getByRole("img"))).toEqual([320, 900]);
  await lookAt(page, info, "from-list");
  await page.keyboard.press("Escape");
  await expect(dialog).toHaveCount(0);

  await page.getByRole("button", { name: "工具面板" }).click(); // 先收起來，手機上才只有一個抽屜
  await page.setViewportSize({ width: 375, height: 812 });
  await expect(page.getByRole("dialog")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await page.locator("header button").last().click(); // 手機頂列的工具面板，按鈕只有圖示
  await page.getByRole("button", { name: "PROJECT" }).click();
  const row = page.getByRole("button", { name: "logo.svg" });
  await row.click();
  await expect(page.getByRole("dialog", { name: "logo.svg" })).toBeVisible();
  await shot(page, info, "from-list-phone");
  await page.getByRole("dialog", { name: "logo.svg" }).getByRole("button", { name: "關閉" }).click();
  await expect(page.getByRole("dialog", { name: "logo.svg" })).toHaveCount(0);
  await expect(row).toBeVisible();

  const stranger = await newSoulAccount(await adminLogin(), "picture-stranger", []);
  const address = `${API_ORIGIN}/v1/ui/projects/${PROJECT}/image?path=${encodeURIComponent(SPACED)}`;
  expect((await request.get(address, { headers: { Authorization: `Bearer ${stranger.token}` } })).status()).toBe(403);
  expect((await request.get(address)).status()).toBe(401);
});
