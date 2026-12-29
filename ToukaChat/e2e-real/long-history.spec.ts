import { expect, test, type Locator, type Page, type TestInfo } from "@playwright/test";
import type { TreeHistory } from "@/lib/tree_history";
import { adminLogin, createChat, createSoul, createUser, disableHooks, login, savedMessages } from "./lib/api";
import { FAKE_MODEL_ID, FAKE_TEXT_REPLY } from "./lib/constants";
import { modelCalls, resetRecorders } from "./lib/control";
import type { ModelCall } from "./lib/fake_model";
import { answered, asked, longHistory, pngUrl, scrollTop, wheelUntil } from "./lib/history";
import { clickChatInList, expectNoSaveNotice, loginInBrowser, sendMessage, shot } from "./lib/ui";

// 聊天只送這一則，前面的歷史由伺服器從剛存好的那份組（ADR-0386）：瀏覽器送出的請求只有一則，
// 模型照樣看到這條分支的每一則、照片、做過的步驟和插話。無痕沒有存檔，照舊送整段。
const PASSWORD = "long-history-password-1";
const SEED_EPOCH_MS = 1_790_000_000_000;
const TOOL_RECORD = "〔工具紀錄";
const PHOTO_LEFT_OUT = "[Attached file: a photo, no longer sent";
const HOLD_ON = "先看第三頁再回答";

/** 瀏覽器送出的一次聊天請求。 */
interface Wire {
  messages: { role: string; content: string }[];
  ui_persistence: { mode: string; stored_history?: boolean };
}

const message = (page: Page, text: string): Locator => page.locator(".group\\/msg").filter({ hasText: text });

/** 存對話的請求也有 messages（一棵樹），聊天的是一串。 */
function chatRequests(page: Page): Wire[] {
  const sent: Wire[] = [];
  page.on("request", (one) => {
    if (one.method() === "POST" && one.url().includes("/chat/completions")) sent.push(one.postDataJSON() as Wire);
  });
  return sent;
}

/** 這一輪做完、存好。 */
async function settled(page: Page): Promise<void> {
  await expect(message(page, FAKE_TEXT_REPLY).last()).toBeVisible();
  await expect(page.getByTitle("停止", { exact: true })).toHaveCount(0);
  await page.waitForLoadState("networkidle");
  await expectNoSaveNotice(page);
}

/** 做一件事讓靈魂回答一次；回模型收到的那一次。瀏覽器只能送出一個請求，裡面只有 `said`。 */
async function turn(page: Page, wires: Wire[], said: string, act: () => Promise<void>): Promise<ModelCall> {
  await resetRecorders();
  const before = wires.length;
  await act();
  await expect.poll(async () => (await modelCalls()).length).toBe(1);
  await settled(page);
  expect(wires.slice(before).map((wire) => wire.messages)).toEqual([[{ role: "user", content: said }]]);
  expect(wires.at(-1)?.ui_persistence).toMatchObject({ mode: "persistent", stored_history: true });
  const calls = await modelCalls();
  expect(calls).toHaveLength(1);
  return calls[0];
}

/** 這幾段字照順序都在模型收到的內容裡。 */
function expectInOrder(call: ModelCall, parts: string[]): void {
  const places = parts.map((part) => call.allText.indexOf(part));
  expect(places.every((at) => at >= 0), `missing: ${parts.filter((_, i) => places[i] < 0).join(" | ").slice(0, 300)}`).toBe(true);
  expect(places).toEqual([...places].sort((a, b) => a - b));
}

/** 一個新帳號、它的靈魂、一段對話，登入後開著。 */
async function openChat(page: Page, name: string, title: string, messages?: TreeHistory): Promise<{ id: string; token: string }> {
  const admin = await adminLogin();
  await disableHooks(admin);
  const [soul, email, id] = [`${name}Soul`, `${name.toLowerCase()}@touka.io`, `${name.toLowerCase()}-chat`];
  await createSoul(admin, soul, undefined, FAKE_MODEL_ID);
  await createUser(admin, email, PASSWORD, [soul]);
  const token = await login(email, PASSWORD);
  await createChat(token, { id, title, agentId: soul, updatedAt: SEED_EPOCH_MS, messages });
  await loginInBrowser(page, email, PASSWORD);
  await clickChatInList(page, title);
  return { id, token };
}

/** 淺色、深色、手機 375 寬各一張。 */
async function lookAt(page: Page, info: TestInfo, step: string, at: string): Promise<void> {
  for (const theme of ["light", "dark"]) {
    await page.evaluate((newValue) => window.dispatchEvent(new StorageEvent("storage", { key: "touka_theme_mode", newValue })), theme);
    await expect(page.locator("html")).toHaveClass(new RegExp(`(^| )${theme}( |$)`));
    await shot(page, info, `${step}-${theme}`);
  }
  await page.setViewportSize({ width: 375, height: 812 });
  await expect(page.getByRole("dialog")).toBeVisible(); // 對話清單的抽屜
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(message(page, at).last()).toBeInViewport();
  await shot(page, info, `${step}-dark-phone-375`);
  await page.setViewportSize({ width: 1280, height: 720 });
  // 換寬度會整頁重新掛上，清單先停在最頂端、過一下才捲到最後一則：側欄回來了、最後一則在畫面裡，才算換好
  await expect(page.getByRole("button", { name: "無痕對話" })).toBeVisible();
  await expect(message(page, at).last()).toBeInViewport();
}

test("再說一句、重新產生、修改重送、切回另一條再說：每次只送這一則，模型看得到整條分支", async ({ page }, info) => {
  test.setTimeout(300_000);
  const photo = pngUrl(320, 180, [70, 130, 180]);
  const seed = longHistory("長", 3, { withImage: [1], withSteps: [2], image: () => photo });
  seed.messages["長-a3"] = { ...seed.messages["長-a3"], interjections: [{ id: "note-1", text: HOLD_ON, step: 1, status: "delivered", urgent: false, created_at: 1 }] };
  const wires = chatRequests(page);
  const { id, token } = await openChat(page, "LongTalk", "很長的那段對話", seed);
  await expect(page.getByText(answered("長", 3))).toBeVisible();
  const before = [
    asked("長", 1), photo, answered("長", 1), asked("長", 2), TOOL_RECORD, answered("長", 2), asked("長", 3), HOLD_ON, answered("長", 3),
  ];

  const said = await turn(page, wires, "再說一句", () => sendMessage(page, "再說一句"));
  expectInOrder(said, [...before, "再說一句"]);

  // 重新產生：從同一則再問一次，剛才那則回覆不在這條分支上
  const again = await turn(page, wires, "再說一句", async () => {
    await message(page, FAKE_TEXT_REPLY).last().hover();
    await message(page, FAKE_TEXT_REPLY).last().getByTitle("重新產生").click();
  });
  expectInOrder(again, [...before, "再說一句"]);
  expect(again.allText).not.toContain(FAKE_TEXT_REPLY);
  await expect(page.getByText("2/2", { exact: true })).toBeVisible();

  // 修改重送：改的那則換掉原本的
  const edited = await turn(page, wires, "改成這樣說", async () => {
    await message(page, "再說一句").last().hover();
    await message(page, "再說一句").last().getByTitle("編輯").click();
    await page.locator("textarea").first().fill("改成這樣說");
    await page.getByRole("button", { name: "儲存並重送" }).click();
  });
  expectInOrder(edited, [...before, "改成這樣說"]);
  expect(edited.allText).not.toContain("再說一句");

  // 切回原本那一條再說：看到的是那一條，不是剛才那條
  await message(page, "改成這樣說").last().hover();
  await message(page, "改成這樣說").last().getByTitle("上一個分支").click();
  await expect(message(page, "再說一句").last()).toBeVisible();
  await settled(page);
  const other = await turn(page, wires, "接著這一條說", () => sendMessage(page, "接著這一條說"));
  expectInOrder(other, [...before, "再說一句", FAKE_TEXT_REPLY, "接著這一條說"]);
  expect(other.allText).not.toContain("改成這樣說");

  // 存檔裡每一則都在、照原樣：組給模型看的字沒有寫回去
  const kept = await savedMessages(token, id);
  for (const node of Object.values(seed.messages)) {
    expect(kept.find((one) => one.id === node.id)).toMatchObject({ content: node.content });
  }
  await lookAt(page, info, "talk", "接著這一條說");
});

test("照片很多的對話：較早的換成一句話，最新的照附；畫面與存檔一張都不少", async ({ page }, info) => {
  const rounds = 24;
  const photos = Array.from({ length: rounds }, (_, i) => pngUrl(160, 90, [10 * i, 200 - 5 * i, 120]));
  const left = [...photos];
  const all = Array.from({ length: rounds }, (_, i) => i + 1);
  const seed = longHistory("照", rounds, { withImage: all, image: () => left.shift()! });
  const wires = chatRequests(page);
  const { id, token } = await openChat(page, "ManyPhotos", "照片很多的對話", seed);
  await expect(page.getByText(answered("照", rounds))).toBeVisible();

  const sent = await turn(page, wires, "這些照片怎麼樣", () => sendMessage(page, "這些照片怎麼樣"));
  const attached = photos.map((photo) => sent.allText.includes(photo));
  const first = attached.indexOf(true);
  expect(first).toBeGreaterThan(0);
  expect(attached.slice(first)).toEqual(Array(rounds - first).fill(true)); // 從某一張起全部照附
  expect(rounds - first).toBeGreaterThanOrEqual(8);
  expect(sent.allText.split(PHOTO_LEFT_OUT)).toHaveLength(first + 1);
  expectInOrder(sent, [asked("照", 1), PHOTO_LEFT_OUT, answered("照", 1), photos[first], asked("照", rounds), photos[rounds - 1]]);

  const kept = await savedMessages(token, id) as { id: string; attachment?: { url: string } }[];
  expect(all.map((n) => kept.find((one) => one.id === `照-q${n}`)?.attachment?.url)).toEqual(photos);
  await lookAt(page, info, "photos", "這些照片怎麼樣");
  // 換成一句話的那幾張，往上滑還看得到
  await wheelUntil(page, async () => (await scrollTop(page)) <= 0);
  await expect(message(page, asked("照", 1)).getByRole("img", { name: "Uploaded" })).toHaveAttribute("src", photos[0]);
  await expect(page.getByText("no longer sent")).toHaveCount(0);
  await shot(page, info, "photos-first");
});

test("無痕對話：沒有存檔可以組，照舊送整段", async ({ page }, info) => {
  const wires = chatRequests(page);
  await openChat(page, "NoTrace", "無痕以外的那段");
  await page.getByRole("button", { name: "無痕對話" }).click();
  await resetRecorders();
  await sendMessage(page, "無痕第一句");
  await settled(page);
  await sendMessage(page, "無痕第二句");
  await expect.poll(async () => (await modelCalls()).length).toBe(2);
  await settled(page);

  const talk = ["無痕第一句", FAKE_TEXT_REPLY, "無痕第二句"];
  expect(wires.map((wire) => wire.messages.map((one) => one.content))).toEqual([talk.slice(0, 1), talk]);
  for (const wire of wires) {
    expect(wire.ui_persistence).toMatchObject({ mode: "incognito" });
    expect(wire.ui_persistence).not.toHaveProperty("stored_history");
  }
  expectInOrder((await modelCalls())[1], talk);
  await shot(page, info, "incognito");
});
