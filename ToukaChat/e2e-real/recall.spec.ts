import { expect, test, type Page, type TestInfo } from "@playwright/test";
import { deleteChatInList } from "./lib/activity";
import { adminLogin, createChat, createProject, createSoul, latestSessionId, savedMessages, savedSnapshot, setSlidingWindow } from "./lib/api";
import { FAKE_TEXT_REPLY } from "./lib/constants";
import { addMemory, modelCalls, resetRecorders } from "./lib/control";
import type { ModelCall } from "./lib/fake_model";
import { clickChatInList, composer, loginInBrowser, newChatWith, openChat, openSideMenu, renameChat, sendMessage, shot } from "./lib/ui";

// 自動想起以前的對話（ADR-0385）：送出去的請求裡有那一則、回覆下面有灰字、按得到那段對話；
// 沙盒預設關（global-setup.ts），這裡從設定頁打開，也順便驗那個開關。
const SOUL = "RemindedSoul";
const SAID = "我對蝦子過敏，吃了會喘不過氣";
const DINNER = "晚餐想煮蝦子義大利麵";
const TALK = "不能吃的東西"; // 別的實際驗證檔也有「過敏的事」，同一次跑時清單上會有兩段
const LINE = /^〔系統當時想起（系統附加，回覆時不要寫這段）：\d{4}\/\d{2}\/\d{2} #[0-9a-f]{16}〕$/;

let token = "";

test.beforeAll(async () => {
  token = await adminLogin();
  await createSoul(token, SOUL);
});

test.beforeEach(async () => {
  await resetRecorders();
});

test.afterAll(async () => {
  await setSlidingWindow(token, { recall_enabled: false });
});

const greyLine = (page: Page) => page.getByRole("button", { name: /^想起了 1 則以前說過的話$|^想起了自己記下的 1 件事$|^翻了 [\d/～]+ 的對話$/ });

/** 換版面、重新整理會重新掛上，灰字又收起來：沒展開才按。 */
async function unfold(page: Page): Promise<void> {
  if ((await greyLine(page).getAttribute("aria-expanded")) !== "true") await greyLine(page).click();
  await expect(greyLine(page)).toHaveAttribute("aria-expanded", "true");
}

/** 設定頁：打開或關掉自動想起，存好才算。 */
async function switchRecall(page: Page, info: TestInfo, on: boolean): Promise<void> {
  await openChat(page);
  await openSideMenu(page);
  await page.getByRole("menuitem", { name: "設定", exact: true }).click();
  await page.getByRole("button", { name: "對話", exact: true }).click();
  await page.getByText("滑動視窗", { exact: true }).first().click();
  const recall = page.getByRole("switch", { name: "自動想起以前的對話" });
  await expect(recall).toBeChecked({ checked: !on });
  await recall.click();
  const saved = page.waitForResponse((response) =>
    response.url().endsWith("/system/sliding_window") && response.request().method() === "POST");
  await page.getByRole("button", { name: "儲存設定" }).click();
  expect((await saved).request().postDataJSON()).toHaveProperty("recall_enabled", on);
  await expect(recall).toBeChecked({ checked: on });
  await shot(page, info, `setting-${on ? "on" : "off"}`, recall);
  await openChat(page);
}

/** 在新的一段對話說一句，等回覆存好；回傳送給模型的請求。 */
async function sayInNewChat(page: Page, text: string, soul = SOUL): Promise<ModelCall> {
  await resetRecorders();
  await newChatWith(page, soul);
  await sendMessage(page, text);
  await expect(page.getByText(FAKE_TEXT_REPLY)).toBeVisible();
  const sent = (await modelCalls()).filter((call) => call.lastText.includes(text));
  expect(sent).toHaveLength(1);
  await expect(composer(page)).toBeEnabled();
  return sent[0];
}

/** 索引在背景跟上：想不起來就換一段新對話再問，最多三次，不等固定秒數。 */
async function askUntilBroughtUp(page: Page, text = DINNER, expected = SAID, soul = SOUL): Promise<ModelCall> {
  for (let left = 3; left > 1; left -= 1) {
    const sent = await sayInNewChat(page, text, soul);
    if (sent.lastText.includes(expected)) return sent;
  }
  return sayInNewChat(page, text, soul);
}

/** 存在回覆裡的那一行（後端組好的）。 */
async function savedLine(sessionId: string): Promise<string> {
  const reply = (await savedMessages(token, sessionId)).find(({ role }) => role === "assistant");
  const notices = (reply as { notices?: { kind: string; params: Record<string, string> }[] }).notices ?? [];
  return notices.find(({ kind }) => kind === "recalled")?.params.note ?? "";
}

/** 手機 375 寬展開灰字拍一張：每列（一列都沒有就是收合的那一行）至少 24px 高，短短的對話與專案名稱不能被切掉，也不能撐出橫向捲軸。 */
async function lookOnPhone(page: Page, info: TestInfo, step: string): Promise<void> {
  await page.setViewportSize({ width: 375, height: 812 });
  await expect(page.getByRole("dialog")).toBeVisible(); // 對話清單的抽屜
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await unfold(page);
  const [height, cut, tooWide] = await page.evaluate(() => [
    (document.querySelector('[data-testid="recalled-notice"] li') ?? document.querySelector('[data-testid="recalled-notice"] button')!).getBoundingClientRect().height,
    [...document.querySelectorAll('[data-testid="recalled-notice"] li .truncate')].filter((element) => element.scrollWidth > element.clientWidth).length,
    [document.documentElement, ...document.querySelectorAll("[data-virtuoso-scroller]")]
      .filter((element) => element.scrollWidth > element.clientWidth + 1).length,
  ]);
  expect(height).toBeGreaterThanOrEqual(24);
  expect(cut).toBe(0);
  expect(tooWide).toBe(0);
  await shot(page, info, step, page.getByTestId("recalled-notice"));
}

/** 深色、手機 375 寬各一張；``talk``：灰字裡列著哪段對話，只翻日期的沒有。 */
async function lookAt(page: Page, info: TestInfo, talk: string | null = TALK): Promise<void> {
  for (const theme of ["light", "dark"]) {
    await page.evaluate((newValue) => window.dispatchEvent(new StorageEvent("storage", { key: "touka_theme_mode", newValue })), theme);
    await expect(page.locator("html")).toHaveClass(new RegExp(`(^| )${theme}( |$)`));
    await shot(page, info, theme, page.getByTestId("recalled-notice"));
  }
  await lookOnPhone(page, info, "dark-phone-375");
  if (talk) await expect(page.getByRole("button", { name: `打開對話「${talk}」` })).toBeVisible();
  await page.setViewportSize({ width: 1280, height: 720 });
  await expect(page.getByRole("treeitem", talk ? { name: talk } : {}).first()).toBeVisible(); // 電腦版的清單出來才算換好版面
}

test("想起以前說過的話：請求裡有那一則、灰字點得開、按得到那段對話；重新整理還在、關掉就沒有、刪掉就不再想起", async ({ page }, info) => {
  test.setTimeout(300_000);
  await loginInBrowser(page);
  await switchRecall(page, info, true);
  await sayInNewChat(page, SAID);
  const first = await latestSessionId(token);
  await renameChat(page, (await savedSnapshot(token, first)).session.title, TALK);
  await expect.poll(async () => (await savedSnapshot(token, first)).session.title).toBe(TALK);

  const asked = await askUntilBroughtUp(page);
  expect(asked.lastText).toContain(SAID);
  await expect(greyLine(page)).toHaveAttribute("aria-expanded", "false");
  await greyLine(page).press("Enter");
  await expect(greyLine(page)).toHaveAttribute("aria-expanded", "true");
  await expect(page.getByTestId("recalled-notice").getByRole("listitem")).toHaveText(new RegExp(`^\\d{4}/\\d{1,2}/\\d{1,2}${TALK}$`));
  await shot(page, info, "open");

  // 再說一句：上一則回覆的開頭帶著存下來的那一行，一字不差
  const dinner = await latestSessionId(token);
  const line = await savedLine(dinner);
  expect(line).toMatch(LINE);
  await resetRecorders();
  await sendMessage(page, "那要先買什麼");
  await expect(page.getByText(FAKE_TEXT_REPLY)).toHaveCount(2);
  const [next] = (await modelCalls()).filter((call) => call.lastText.includes("那要先買什麼"));
  expect(next.allText).toContain(`${line}\n\n${FAKE_TEXT_REPLY}`);

  await page.reload();
  await composer(page).waitFor();
  await expect(greyLine(page)).toBeVisible();
  await unfold(page);
  await lookAt(page, info);
  await unfold(page);
  await page.getByRole("button", { name: `打開對話「${TALK}」` }).click();
  await expect(page.getByText(SAID)).toBeVisible();
  await expect(greyLine(page)).toHaveCount(0);

  // 關掉：同一句問話什麼都不帶
  await switchRecall(page, info, false);
  expect((await sayInNewChat(page, DINNER)).lastText).not.toContain(SAID);
  await expect(page.getByTestId("recalled-notice")).toHaveCount(0);

  // 再打開還想得起來；刪掉那段之後就不會了，那時的灰字說已刪除
  await switchRecall(page, info, true);
  expect((await askUntilBroughtUp(page)).lastText).toContain(SAID);
  await deleteChatInList(page, TALK);
  await expect(page.getByRole("treeitem", { name: TALK })).toHaveCount(0);
  await unfold(page);
  await expect(page.getByTestId("recalled-notice").getByRole("listitem")).toContainText(`${TALK}（已刪除）`);
  await shot(page, info, "deleted");
  expect((await sayInNewChat(page, DINNER)).lastText).not.toContain(SAID);
  await expect(page.getByTestId("recalled-notice")).toHaveCount(0);
});

test("想起的就在目前這一段：寫明是這段較早的部分，沒有按了不會動的按鈕", async ({ page }, info) => {
  const id = "recall-itself";
  const params = { count: 1, session_1: id, title_1: "聊到現在的家", at_1: 1_790_000_000_000, ref_1: "3fa9c1d2e4b5a697" };
  const updatedAt = Date.now(); // 排在清單最上面，才不會收進「還有 n 個」；不能寫未來的日子，後面的測試會一直拿到這段
  await createChat(token, { id, title: "聊到現在的家", agentId: SOUL, updatedAt, messages: { currentId: "a1", messages: {
    u1: { id: "u1", parentId: null, childrenIds: ["a1"], role: "user", content: "那時候說了什麼" },
    a1: { id: "a1", parentId: "u1", childrenIds: [], role: "assistant", content: "在更前面", notices: [{ kind: "recalled", params }] },
  } } });
  await loginInBrowser(page);
  await clickChatInList(page, "聊到現在的家");
  await expect(greyLine(page)).toBeVisible();
  await lookOnPhone(page, info, "phone-375");
  const row = page.getByTestId("recalled-notice").getByRole("listitem");
  await expect(row.getByText("這段對話較早的部分", { exact: true })).toBeInViewport({ ratio: 1 });
  await expect(row.getByRole("button")).toHaveCount(0);
});

test("別的專案說過的、靈魂自己記下的：請求裡寫明是哪個專案、標「你記下的」；灰字點開看得到，下一輪那一行還在", async ({ page }, info) => {
  test.setTimeout(300_000);
  const [talk, ask] = ["部署的事", "部署腳本跑不動"];
  const [said, noted, whale] = ["部署腳本要先登入", "他習慣半夜跑部署腳本", "他答應過週末去看鯨魚標本"];
  const at = 1_789_200_000_000; // 2026/9/12
  await setSlidingWindow(token, { recall_enabled: true });
  await createProject(token, "recall-project", "甲站");
  await createChat(token, { id: "recall-in-project", title: talk, agentId: SOUL, projectId: "recall-project", updatedAt: Date.now(),
    messages: { currentId: "u1", messages: { u1: { id: "u1", parentId: null, childrenIds: [], role: "user", content: said, timestamp: at } } } });
  await loginInBrowser(page);

  // 一般對話裡問：寫明是哪個專案的哪段對話
  const first = await askUntilBroughtUp(page, ask, said);
  expect(first.lastText).toContain(`| 專案「甲站」的對話「${talk}」 | 他送的訊息 | #`);
  expect(first.lastText).not.toContain("你記下的");
  await unfold(page);
  const rows = page.getByTestId("recalled-notice").getByRole("listitem");
  await expect(rows).toHaveText([`2026/9/12${talk}（專案「甲站」）`]);

  // 它記下一件：同一句再問，多一行「你記下的」
  addMemory(SOUL, noted, "recall-in-project", "u1", at);
  expect((await askUntilBroughtUp(page, ask, noted)).lastText).toContain(`[2026-09-12 | 你記下的] ${noted}`);
  await unfold(page);
  await expect(rows).toHaveText([`2026/9/12${talk}（專案「甲站」）`, "2026/9/12 靈魂自己記下的事"]);
  await expect(page.getByTestId("recalled-notice")).not.toContainText("半夜"); // 灰字只有日期，沒有內容
  await lookAt(page, info, talk);

  // 只想起記下的：收合那一行照實寫；下一輪那則回覆前面帶著日期
  addMemory(SOUL, whale, "recall-in-project", "u1-whale", at);
  expect((await askUntilBroughtUp(page, "鯨魚標本的門票多少錢", whale)).lastText).toContain(`| 你記下的] ${whale}`);
  await expect(greyLine(page)).toHaveText("想起了自己記下的 1 件事");
  await shot(page, info, "only-noted", page.getByTestId("recalled-notice"));
  await resetRecorders();
  await sendMessage(page, "那要先買什麼");
  await expect(page.getByText(FAKE_TEXT_REPLY)).toHaveCount(2);
  const [next] = (await modelCalls()).filter((call) => call.lastText.includes("那要先買什麼"));
  expect(next.allText).toContain(`〔系統當時想起（系統附加，回覆時不要寫這段）：你記下的 2026/09/12〕\n\n${FAKE_TEXT_REPLY}`);
});

test("問「今天我們聊過什麼」：請求裡列出今天的對話和他說的，灰字寫翻了哪一天；下一輪那一行還在、重新整理還在", async ({ page }, info) => {
  test.setTimeout(300_000);
  const [soul, said, ask] = ["DiarySoul", "鯨魚標本室漏水了，先拿桶子接著", "今天我們聊過什麼"];
  await createSoul(token, soul);
  await setSlidingWindow(token, { recall_enabled: true });
  await loginInBrowser(page);
  await sayInNewChat(page, said, soul);

  const asked = await askUntilBroughtUp(page, ask, said, soul);
  expect(asked.lastText).toMatch(/他問的是 \d{4}-\d{2}-\d{2} 00:00 到 .+（台北時間）：\d 段對話、\d 則。/);
  expect(asked.lastText).toMatch(new RegExp(`\n> \\d{2}-\\d{2} \\d{2}:\\d{2} 他送的訊息：${said}\n`));
  expect(asked.lastText).not.toContain(FAKE_TEXT_REPLY); // 靈魂回他的沒有列
  await expect(greyLine(page)).toHaveText(/^翻了 \d{4}\/\d{1,2}\/\d{1,2} 的對話$/);
  await unfold(page);
  await expect(page.getByTestId("recalled-notice")).not.toContainText("鯨魚");
  await lookAt(page, info, null);

  await resetRecorders();
  await sendMessage(page, "那要先買什麼");
  await expect(page.getByText(FAKE_TEXT_REPLY)).toHaveCount(2);
  const [next] = (await modelCalls()).filter((call) => call.lastText.includes("那要先買什麼"));
  expect(next.allText).toMatch(new RegExp(`〔系統當時想起（系統附加，回覆時不要寫這段）：\\d{4}/\\d{2}/\\d{2} 的對話〕\n\n${FAKE_TEXT_REPLY}`));
  await page.reload();
  await composer(page).waitFor();
  await expect(greyLine(page)).toBeVisible();
});
