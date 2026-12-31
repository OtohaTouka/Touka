import { expect, test, type APIRequestContext, type Page, type TestInfo } from "@playwright/test";
import { adminLogin, createChat, createSoul, latestSessionId, savedMessages, savedSnapshot } from "./lib/api";
import { FAKE_TEXT_REPLY } from "./lib/constants";
import { modelCalls, resetRecorders } from "./lib/control";
import { FakeHelper, openLocalHelperTab, pairAndConnect } from "./lib/fake_helper";
import type { ModelCall } from "./lib/fake_model";
import { backToDesktop, clickChatInList, composer, loginInBrowser, newChatWith, openChat, renameChat, sendMessage, shot } from "./lib/ui";

// 設定的變動告訴靈魂（ADR-0397）：在設定頁關掉一個資料夾的上網，下一句它就知道什麼時候、誰改的；之後那一行留在歷史裡，不再重說。
// 小幫手是假的，資料夾不是任何人電腦上的位置。時間是當下的，只比樣子。
const SOUL = "HearsChangesSoul";
const TALK = "上網開開關關";
const NAME = "上網測試";
const PATH = `Z:\\E2E\\${NAME}`;
const FOLDER = { name: NAME, path: PATH, writable: true, usable: true, executable: true };
const BLOCK = "<environment_changes>";
const AT = String.raw`\d{4}/\d{2}/\d{2} \d{2}:\d{2}`;
const TURNED_OFF = `${AT} internet turned off in folder "${NAME}" \\(by the user, in Touka\\)`;
// 小幫手視窗打開的：下一次看的時候才發現，時間可能是一段
const TURNED_ON = `(?:between ${AT} and )?${AT} internet turned on in folder "${NAME}" \\(by the user, in the local helper\\)`;
/** 這一輪附在他那句話最後面的整段；後面不能再有別的。 */
const told = (line: string) => new RegExp(`\\n\\n${BLOCK}\\nSystem notice \\(not a message from the user\\): [^\\n]+\\n- ${line}\\n</environment_changes>$`);
/** 下一輪起留在那則回覆前面的那一行。 */
const kept = (line: string) => new RegExp(`〔系統當時告知（系統附加，回覆時不要寫這段）：${line}〕\\n\\n${FAKE_TEXT_REPLY}`);

const notice = (page: Page) => page.getByTestId("environment-notice").last();
const greyLine = (page: Page) => notice(page).getByRole("button");

async function unfold(page: Page): Promise<void> {
  if ((await greyLine(page).getAttribute("aria-expanded")) !== "true") await greyLine(page).press("Enter");
  await expect(greyLine(page)).toHaveAttribute("aria-expanded", "true");
}

/** 說一句，等第 n 則回覆存好；回傳送給模型的那一次。 */
async function say(page: Page, admin: string, words: string, replies: number): Promise<ModelCall> {
  await resetRecorders();
  await sendMessage(page, words);
  await expect.poll(async () => (await modelCalls()).some((call) => call.lastText.includes(words))).toBe(true);
  const chat = await latestSessionId(admin);
  await expect.poll(async () => (await savedMessages(admin, chat)).filter(({ role, content }) => role === "assistant" && content).length).toBe(replies);
  await expect(composer(page)).toBeEnabled();
  const sent = (await modelCalls()).filter((call) => call.lastText.includes(words));
  expect(sent).toHaveLength(1);
  return sent[0];
}

/** 淺色、深色各一張，再縮成手機 375 寬：每列至少 24px 高、沒有橫向捲軸、沒有字跑到外面。 */
async function lookAt(page: Page, info: TestInfo, step: string): Promise<void> {
  for (const theme of ["light", "dark"]) {
    await page.evaluate((newValue) => window.dispatchEvent(new StorageEvent("storage", { key: "touka_theme_mode", newValue })), theme);
    await expect(page.locator("html")).toHaveClass(new RegExp(`(^| )${theme}( |$)`));
    await shot(page, info, `${step}-${theme}`, notice(page));
  }
  await page.setViewportSize({ width: 375, height: 812 });
  await expect(page.getByRole("dialog")).toBeVisible(); // 對話清單的抽屜
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await unfold(page);
  const [lowest, tooWide] = await notice(page).evaluate((element) => [
    Math.min(...[...element.querySelectorAll("button, li")].map((one) => one.getBoundingClientRect().height)),
    [document.documentElement, ...document.querySelectorAll("[data-virtuoso-scroller]"), element, ...element.querySelectorAll("li")]
      .filter((one) => one.scrollWidth > one.clientWidth + 1).length,
  ]);
  expect(lowest).toBeGreaterThanOrEqual(24);
  expect(tooWide).toBe(0);
  await shot(page, info, `${step}-dark-phone-375`, notice(page));
  await backToDesktop(page);
}

async function closeNetwork(page: Page, helper: FakeHelper): Promise<void> {
  helper.answers.revoke = () => helper.shrunk({ name: NAME, network: false });
  await page.getByRole("button", { name: `關掉「${NAME}」上網` }).click();
  await page.getByRole("button", { name: "確定", exact: true }).click();
  await expect(page.getByText(new RegExp(`^已關掉「${NAME}」上網`))).toBeVisible();
  await helper.open([FOLDER], { online: [] });
}

async function talkWithHelper(page: Page, request: APIRequestContext, info: TestInfo, helper: FakeHelper, admin: string): Promise<void> {
  helper.lease = "settings-changed-lease"; // 開著租約才列得出跑程式的工具，資料夾那一行才會寫能不能上網
  await helper.open([FOLDER], { online: [PATH] });
  await helper.report();
  await expect(page.getByText(/^租約開著，還剩/)).toBeVisible(); // 第一次輪詢可能還沒帶租約，會佔住幾秒
  await page.getByRole("button", { name: `選哪些靈魂可以用「${NAME}」` }).click();
  await page.getByRole("checkbox", { name: SOUL }).click();
  await expect(page.getByText(new RegExp(`^可以用的靈魂：.*${SOUL}`))).toBeVisible();

  // 對話開始以前改的不說；固定的說明有一句
  await openChat(page);
  await newChatWith(page, SOUL);
  const first = await say(page, admin, "現在可以上網嗎", 1);
  expect(first.lastText).toContain(`"${NAME}"`);
  expect(first.lastText).toContain("(they may reach the internet)"); // 第一次看到的不算變動，沒有時間
  expect(first.allText).not.toContain(BLOCK);
  expect(first.systemText.split("Touka adds an environment_changes block").length - 1).toBe(1);
  await expect(page.getByTestId("environment-notice")).toHaveCount(0);
  const chat = await latestSessionId(admin);
  await renameChat(page, (await savedSnapshot(admin, chat)).session.title, TALK);
  await expect.poll(async () => (await savedSnapshot(admin, chat)).session.title).toBe(TALK);

  // 在設定頁關掉：下一句的最後面有什麼時候、誰關的
  await openLocalHelperTab(page);
  await closeNetwork(page, helper);
  await openChat(page);
  await clickChatInList(page, TALK);
  const second = await say(page, admin, "再試一次", 2);
  expect(second.lastText).toMatch(told(TURNED_OFF));
  expect(second.lastText).toMatch(new RegExp(`it is off for this folder \\(since ${AT}\\)`));
  await expect(greyLine(page)).toHaveText("已告訴靈魂：有 1 項設定改過");
  await expect(greyLine(page)).toHaveAttribute("aria-expanded", "false");
  await unfold(page);
  await expect(notice(page).getByRole("listitem")).toHaveText(new RegExp(`^\\d{4}/\\d{1,2}/\\d{1,2} .+ 「${NAME}」的上網關掉了（在 Touka 按的）$`));
  await expect(page.getByTestId("turn-warning-list")).toHaveCount(0);
  await shot(page, info, "told", notice(page));

  // 小幫手那邊又打開：說新的這一次，上一次的那一行留在歷史裡
  await helper.open([FOLDER], { online: [PATH] });
  const third = await say(page, admin, "那現在呢", 3);
  expect(third.lastText).toMatch(told(TURNED_ON));
  expect(third.allText).toMatch(kept(TURNED_OFF));

  // 沒有新的：不附。兩次變動與時間都在歷史裡，送過的字一個都沒變
  const asked = "剛才發生什麼事";
  const fourth = await say(page, admin, asked, 4);
  expect(fourth.allText).not.toContain(BLOCK);
  expect(fourth.allText).toMatch(kept(TURNED_OFF));
  expect(fourth.allText).toMatch(kept(TURNED_ON));
  const before = (call: ModelCall, words: string) => call.allText.slice(0, call.allText.lastIndexOf(words) + words.length);
  expect(fourth.allText.startsWith(before(third, "那現在呢"))).toBe(true);
  expect(third.allText.startsWith(before(second, "再試一次"))).toBe(true);
}

test("在設定頁關掉上網、小幫手又打開：下一句就說，之後留在歷史裡不重說；灰字點得開，重新整理還在", async ({ page, request }, info) => {
  test.setTimeout(300_000);
  const admin = await adminLogin();
  await createSoul(admin, SOUL, ["local_files", "local_terminal"]);
  const { token, key } = await pairAndConnect(page, request);
  const helper = new FakeHelper(request, token, key);
  helper.version = "0.19.0";
  try {
    await talkWithHelper(page, request, info, helper, admin);
  } finally {
    await helper.stop();
  }
  await page.reload();
  await composer(page).waitFor();
  await expect(greyLine(page)).toBeVisible();
  await unfold(page);
  await expect(notice(page).getByRole("listitem")).toHaveText(new RegExp(`「${NAME}」的上網打開了（在小幫手視窗按的）$`));
  await lookAt(page, info, "after-reload");
});

test("存檔裡有五項還有兩項沒列出來：每一項都寫得出來，手機上名稱再長也不會撐出畫面", async ({ page }, info) => {
  const admin = await adminLogin();
  const at = 1_798_610_700_000; // 台北 2026/12/30 14:05
  const long = "a_very_long_folder_name_without_a_space_"; // 40 個字
  const changes: Record<string, string | number>[] = [
    { kind: "network", before: "off", value: "on", by: "helper", at, names: [long, "照片", long, "音樂", long].join("\n"), more_names: 12 },
    { kind: "folder", before: "run", value: "read", by: "unknown", at, after: at - 54_000_000, names: long },
    { kind: "given", before: "none", value: "yes", by: "user", at, names: "<b>遊戲</b> {{by}}" },
    { kind: "lease", before: "on", value: "on", by: "helper", at, times: 3, first: at - 3_600_000 },
    { kind: "helper_version", before: "0.19.0", value: "0.20.0", by: "auto", at, after: at },
  ];
  const params = Object.assign({ v: 1, soul: SOUL, upto_own: 9, count: 5, more: 2 },
    ...changes.map((one, i) => Object.fromEntries(Object.entries(one).map(([field, value]) => [`${field}_${i + 1}`, value]))));
  const title = "設定改了很多項";
  await createChat(admin, { id: "settings-changed-seeded", title, updatedAt: Date.now(), messages: { currentId: "a1", messages: {
    u1: { id: "u1", parentId: null, childrenIds: ["a1"], role: "user", content: "現在怎麼樣" },
    a1: { id: "a1", parentId: "u1", childrenIds: [], role: "assistant", content: "都改好了", notices: [{ kind: "environment_changed", params }] },
  } } });
  await loginInBrowser(page);
  await clickChatInList(page, title);
  await expect(greyLine(page)).toHaveText("已告訴靈魂：有 7 項設定改過");
  await unfold(page);
  const rows = notice(page).getByRole("listitem");
  await expect(rows).toHaveCount(6);
  await expect(rows.nth(0)).toContainText("和另外 12 個資料夾的上網打開了（在小幫手視窗按的）");
  await expect(rows.nth(1)).toContainText(`之間 「${long}」改成只能看（不知道是誰、為什麼）`);
  await expect(rows.nth(2)).toContainText("「<b>遊戲</b> {{by}}」給這個靈魂用（在 Touka 按的）");
  await expect(rows.nth(3)).toContainText("可以跑程式的時間（租約）開始（在小幫手視窗按的；從 ");
  await expect(rows.nth(4)).toContainText("或更早 小幫手現在是 0.20.0 版（自動）");
  await expect(rows.nth(5)).toHaveText("還有 2 項改過，沒有列出來");
  await lookAt(page, info, "many");
});
