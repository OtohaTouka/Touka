import { crc32, deflateSync } from "node:zlib";
import { randomBytes } from "node:crypto";
import { expect, test, type Page } from "@playwright/test";
import { newSoulAccount, PASSWORD, row, seedChats, setTabVisibility, SNAPSHOT_URL } from "./lib/activity";
import { adminLogin, disableHooks, savedMessages, setChatHome, setSlidingWindow, type SavedMessage } from "./lib/api";
import { FAKE_TEXT_REPLY } from "./lib/constants";
import { archivedMessages, archivedUnder } from "./lib/control";
import { answered, asked, distanceToBottom, longHistory, topSpot, trackSpot, visibleSpots, walkUp, wheelUntil } from "./lib/history";
import { clickChatInList, composer, expectNoSaveNotice, loginInBrowser, reloadAndSettle, sendMessage, shot } from "./lib/ui";

// ADR-0264：對話大到存不進去時說得出是太大，字和照片都留著；按「切分」由後端把較早的搬進舊對話庫，再送就成功。
// 前端和後端不同埠：413 沒帶 CORS 標頭的話，瀏覽器只會說連線異常，單元測試看不到。
const ROUNDS = 8;
const TOO_LARGE = "這段對話太大了，這則沒有送出";
const TYPED = "這張也幫我看看";

/** 壓不小的真圖片：畫面照樣畫得出來。 */
function photo(bytes: number): Buffer {
  const width = 512;
  const height = Math.ceil(bytes / (width * 3 + 1));
  const rows = randomBytes(height * (width * 3 + 1));
  for (let y = 0; y < height; y++) rows[y * (width * 3 + 1)] = 0;
  const chunk = (type: string, data: Buffer) => {
    const body = Buffer.concat([Buffer.from(type), data]);
    const size = Buffer.alloc(4);
    size.writeUInt32BE(data.length);
    const check = Buffer.alloc(4);
    check.writeUInt32BE(crc32(body));
    return Buffer.concat([size, body, check]);
  };
  const header = Buffer.alloc(13);
  header.writeUInt32BE(width, 0);
  header.writeUInt32BE(height, 4);
  header.set([8, 2, 0, 0, 0], 8);
  return Buffer.concat([
    Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]),
    chunk("IHDR", header), chunk("IDAT", deflateSync(rows, { level: 0 })), chunk("IEND", Buffer.alloc(0)),
  ]);
}

interface Node { id: string; role: string; content: string; parentId: string | null; childrenIds: string[]; timestamp: number; attachment?: object }

/** 每輪一張約 1 MB 的照片，合起來約 8 MB；第一則和最後一則回覆各有一個沒走的版本。 */
function heavyChat() {
  const messages: Record<string, Node> = {};
  let last: string | null = null;
  const add = (id: string, role: string, content: string, parentId: string | null, extra: object = {}) => {
    messages[id] = { id, role, content, parentId, childrenIds: [], timestamp: 1_790_000_000_000 + Object.keys(messages).length, ...extra };
    if (parentId) messages[parentId].childrenIds.push(id);
  };
  for (let n = 1; n <= ROUNDS; n++) {
    const file = photo(740_000);
    add(`u${n}`, "user", `第 ${n} 句話`, last, {
      attachment: { type: "image", url: `data:image/png;base64,${file.toString("base64")}`, name: `photo-${n}.png`, size: file.length, mime: "image/png" },
    });
    if (n === 1 || n === ROUNDS) add(`old${n}`, "assistant", `第 ${n} 則回覆，沒走的版本`, `u${n}`);
    add(`a${n}`, "assistant", `第 ${n} 則回覆`, `u${n}`);
    last = `a${n}`;
  }
  return { messages, currentId: last };
}

/** 建好帳號與對話、打開它，附上一張照片送出去，等畫面說太大。回傳核對要用的東西。 */
async function sendOneTooMany(page: Page, name: string) {
  const admin = await adminLogin();
  await disableHooks(admin);
  const soul = `Split${name}`;
  const { email, token } = await newSoulAccount(admin, `split-${name}`, [soul]);
  const id = `split-${name}`;
  const tree = heavyChat();
  await seedChats(token, [{ id, title: "很多照片的對話", agentId: soul, messages: tree }]);
  const before = await savedMessages(token, id);
  await loginInBrowser(page, email, PASSWORD);
  await clickChatInList(page, "很多照片的對話");
  if ((page.viewportSize()?.width ?? 0) < 768) await page.keyboard.press("Escape"); // 手機第一次進來抽屜是開的
  await expect(page.getByText(`第 ${ROUNDS} 則回覆`, { exact: true })).toBeVisible();
  await page.locator('input[type="file"]').setInputFiles({ name: "one-more.png", mimeType: "image/png", buffer: photo(2_600_000) });
  await expect(page.getByAltText("preview")).toBeVisible();
  await composer(page).fill(TYPED);
  await composer(page).press("Enter");
  await expect(page.getByText(TOO_LARGE)).toBeVisible();
  return { soul, token, id, tree, before };
}

/** 沒送出去：字和照片都還在輸入框，畫面和存檔都沒有多一則，也沒有說成連線或保存失敗。 */
async function expectNothingLost(page: Page, sent: { token: string; id: string; before: SavedMessage[] }) {
  await expect(composer(page)).toHaveValue(TYPED);
  await expect(page.getByAltText("preview")).toBeVisible();
  await expect(page.locator(".group\\/msg").filter({ hasText: TYPED })).toHaveCount(0);
  await expect(page.getByText(/連線異常|網路/)).toHaveCount(0);
  await expect(page.getByText("儲存工作階段失敗")).toHaveCount(0);
  await page.getByRole("button", { name: "傳送", exact: true }).click({ trial: true }); // 提示不會自己消失，不能擋在「傳送」上
  expect(await savedMessages(sent.token, sent.id)).toEqual(sent.before);
}

/** 切好了：存檔裡的加舊對話庫裡的，等於切之前的全部，搬走的一欄不少。 */
async function expectAllKept({ soul, token, id, tree, before }: Awaited<ReturnType<typeof sendOneTooMany>>) {
  const kept = (await savedMessages(token, id)).map((message) => message.id);
  const moved = archivedMessages(soul);
  expect([...kept, ...Object.keys(moved)].sort()).toEqual(before.map((message) => message.id).sort());
  expect(Object.keys(moved).length).toBeGreaterThanOrEqual(3);
  for (const [key, stored] of Object.entries(moved)) {
    const { childrenIds: _childrenIds, ...original } = tree.messages[key];
    expect(stored).toEqual({ ...original, archived_whole: true, archived_cut: "split" });
  }
  const under = archivedUnder(soul);
  expect([under.a1, under.old1]).toEqual([id, `${id}~branches`]);
  expect(kept).toContain(`old${ROUNDS}`);
  return kept.length;
}

async function sendAgain(page: Page, sent: { token: string; id: string }, kept: number) {
  await composer(page).press("Enter");
  await expect(page.getByText(FAKE_TEXT_REPLY)).toBeVisible();
  await expect(composer(page)).toHaveValue("");
  await expect(page.getByAltText("preview")).toHaveCount(0);
  await page.waitForLoadState("networkidle");
  await expectNoSaveNotice(page);
  const after = await savedMessages(sent.token, sent.id);
  expect(after).toHaveLength(kept + 2);
  expect(after.find((message) => message.content === TYPED)).toMatchObject({ attachment: { type: "image", name: "one-more.png" } });
}

test("對話太大送不出去：說得出原因，按切分再送就成功，搬走的一則不少", async ({ page }, info) => {
  const sent = await sendOneTooMany(page, "Desk");
  await expectNothingLost(page, sent);
  await shot(page, info, "1-too-large");

  await page.locator("[data-sonner-toast]").getByRole("button", { name: "切分", exact: true }).click();
  await expect(page.getByText(/切分好了：較早的 \d+ 輪搬進舊對話庫/)).toBeVisible();
  await expect(page.getByText(TOO_LARGE)).toHaveCount(0);
  await expect(composer(page)).toHaveValue(TYPED);
  await expect(page.getByAltText("preview")).toBeVisible();
  const kept = await expectAllKept(sent);
  await shot(page, info, "2-split");

  await sendAgain(page, sent, kept);
  await shot(page, info, "3-sent");

  await reloadAndSettle(page);
  await expect(page.getByText(TYPED, { exact: true })).toBeVisible();
  await expect(page.getByText(FAKE_TEXT_REPLY)).toBeVisible();
  await expect(page.getByText("第 1 句話", { exact: true })).toHaveCount(0);
  await expectNoSaveNotice(page);
  await shot(page, info, "4-reloaded");
});

test("拿掉照片改送文字：送得出去，太大的提示跟著收掉", async ({ page }, info) => {
  await sendOneTooMany(page, "Small");
  await page.getByAltText("preview").locator("xpath=..").getByRole("button").click();
  await composer(page).fill("先不傳照片");
  await composer(page).press("Enter");
  await expect(page.getByText(FAKE_TEXT_REPLY)).toBeVisible();
  await expect(page.locator("[data-sonner-toast]").filter({ hasText: TOO_LARGE })).toHaveCount(0);
  await expectNoSaveNotice(page);
  await shot(page, info, "1-sent");
});

test("家對話剪過又切分：提示說往上滑還看得到，正在看的不動，一路往上一則不少、不重複", async ({ page }, info) => {
  const [name, rounds] = ["Big", 40];
  const admin = await adminLogin();
  await disableHooks(admin);
  const { email, token } = await newSoulAccount(admin, "split-home", ["SplitHome"]);
  const image = () => `data:image/png;base64,${photo(740_000).toString("base64")}`;
  const messages = longHistory(name, rounds, { withImage: [28, 29, 31, 33, 35, 37, 39, 40], image }); // 約 8 MB
  await seedChats(token, [{ id: "split-home", title: "很大的家", agentId: "SplitHome", messages }]);
  await setChatHome(token, "split-home", "SplitHome");
  const inChat = async () => (await savedMessages(token, "split-home")).map(({ id }) => id);
  const openHome = () => row(page, /^SplitHome，家對話：/).getByText("SplitHome").click();
  await loginInBrowser(page, email, PASSWORD);
  await openHome();
  await expect(page.getByText(answered(name, rounds))).toBeVisible();

  // 先剪一次、留 14 輪；往上滑，拿到剪掉的那段
  await setSlidingWindow(admin, { enabled: true, trigger_pct: 1, target_floor_pct: 0, summary_budget_pct: 0, min_keep_pairs: 14 });
  await sendMessage(page, `〔剪一次〕 ${"字".repeat(1_500)}`);
  await expect.poll(async () => (await inChat())[0]).toBe(`${name}-q28`);
  await setSlidingWindow(admin, { enabled: false });
  await composer(page).waitFor();
  const reread = page.waitForResponse(SNAPSHOT_URL);
  await setTabVisibility(page, "hidden");
  await setTabVisibility(page, "visible");
  await reread;
  const sees = (mark: string) => async () => (await visibleSpots(page)).some((spot) => spot.mark === mark);
  await wheelUntil(page, sees(asked(name, 20)));

  await page.locator('input[type="file"]').setInputFiles({ name: "one-more.png", mimeType: "image/png", buffer: photo(2_600_000) });
  await expect(page.getByAltText("preview")).toBeVisible();
  await composer(page).fill(TYPED);
  await composer(page).press("Enter");
  await expect(page.getByText(TOO_LARGE)).toBeVisible();
  const before = await inChat();
  // 停在還在對話裡、等一下會被切走的那張照片
  await wheelUntil(page, async () => (await topSpot(page)).mark === asked(name, 29));
  const watching = await topSpot(page);
  const still = trackSpot(page, watching.mark, 3_000);
  await page.locator("[data-sonner-toast]").getByRole("button", { name: "切分", exact: true }).click();
  await expect(page.getByText(/切分好了：較早的 \d+ 輪搬進舊對話庫.*你往上滑還看得到/)).toBeVisible();
  const kept = await inChat();
  expect(kept.length).toBeLessThan(before.length);
  expect(before.slice(-kept.length)).toEqual(kept);
  expect(kept).not.toContain(`${name}-q29`);
  await shot(page, info, "1-split");
  const drift = (await still).map((at) => (at === null ? Infinity : Math.abs(at - watching.y)));
  expect(Math.max(...drift)).toBeLessThanOrEqual(40);

  // 送得出去，回到最底再一路往上：每一則剛好一次、先後對；剛搬走的照片還看得到
  await composer(page).press("Enter");
  await expect.poll(async () => (await inChat()).length).toBe(kept.length + 2);
  await expect(composer(page)).toHaveValue("");
  await page.waitForLoadState("networkidle");
  await expectNoSaveNotice(page);
  expect((await inChat()).slice(0, kept.length)).toEqual(kept);
  const line = Array.from({ length: rounds }, (_, i) => [asked(name, i + 1), answered(name, i + 1)]).flat();
  const expectWholeLine = async () => {
    await expect.poll(() => distanceToBottom(page)).toBeLessThanOrEqual(1);
    const seen = await walkUp(page);
    expect(seen.map(({ mark }) => mark)).toEqual([...line, "〔剪一次〕", "", "", ""]);
    expect(seen.map(({ index }) => index)).toEqual(seen.map((_, i) => seen[0].index + i));
  };
  await expectWholeLine();
  await shot(page, info, "2-top");

  await reloadAndSettle(page);
  await openHome();
  await expect(page.getByText(TYPED, { exact: true })).toBeVisible();
  await expectWholeLine();
  const picture = page.locator("[data-item-index]").filter({ hasText: asked(name, 29) }).getByAltText("Uploaded");
  await wheelUntil(page, sees(asked(name, 29)), 250);
  await expect.poll(() => picture.evaluate((one) => (one as HTMLImageElement).naturalWidth)).toBe(512);
  await shot(page, info, "3-reloaded");
});

test.describe("手機寬度", () => {
  test.use({ viewport: { width: 375, height: 812 } });

  test("手機：提示關掉之後，聊天區上方還按得到切分", async ({ page }, info) => {
    const sent = await sendOneTooMany(page, "Phone");
    await expectNothingLost(page, sent);
    const toast = page.locator("[data-sonner-toast]").filter({ hasText: TOO_LARGE });
    const inToast = await toast.getByRole("button", { name: "切分", exact: true }).boundingBox();
    expect(inToast!.x).toBeGreaterThanOrEqual(0);
    expect(inToast!.x + inToast!.width).toBeLessThanOrEqual(375);
    await shot(page, info, "1-too-large");

    await toast.getByRole("button", { name: "Close toast" }).click();
    await expect(toast).toHaveCount(0);
    const bar = page.getByRole("status").filter({ hasText: "這段對話太大了，存不進新的內容" });
    const button = bar.getByRole("button", { name: "切分", exact: true });
    const box = await button.boundingBox();
    expect(box!.x).toBeGreaterThanOrEqual(0);
    expect(box!.x + box!.width).toBeLessThanOrEqual(375);
    await shot(page, info, "2-bar");
    await button.click();
    await expect(page.getByText(/切分好了：較早的 \d+ 輪搬進舊對話庫/)).toBeVisible();
    await expect(bar).toHaveCount(0);
    const kept = await expectAllKept(sent);
    await shot(page, info, "3-split");
    await sendAgain(page, sent, kept);
  });
});
