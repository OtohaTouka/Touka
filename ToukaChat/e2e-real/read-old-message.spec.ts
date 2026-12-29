import fs from "node:fs";
import path from "node:path";
import { expect, test, type Page, type TestInfo } from "@playwright/test";
import { sendHeld } from "./lib/activity";
import { adminLogin, createChat, createProject, createSoul, disableHooks, savedMessages } from "./lib/api";
import {
  FAKE_AFTER_TOOL_REPLY,
  FAKE_TEXT_REPLY,
  LATE_WORDS,
  MIDDLE_MARK,
  OLD_ERRAND,
  OLD_MESSAGE,
  OLD_MESSAGE_TAIL,
  OLD_MESSAGE_TOPIC,
  readOldMessageRequest,
} from "./lib/constants";
import { holdModelCall, modelCalls, modelHolding, releaseModel, resetRecorders } from "./lib/control";
import { SandboxRepo } from "./lib/git";
import { clickChatInList, composer, loginInBrowser, newChatWith, sendMessage, shot } from "./lib/ui";

// ADR-0277（2026-12-26 修訂）：查以前的對話時，太長的訊息只列開頭、附一個編號；靈魂照抄編號再查，
// 就分段讀到全文。編號不是憑證：同一個人的另一個靈魂拿去也讀不到。
const SOUL = "RecallSoul";
const OTHER_SOUL = "NeighborSoul";
const OLD_CHAT = "read-old-message-chat";
const REQUEST = "E2E_SEQ_READ_OLD_MESSAGE:go 找出我以前寫給你的筆記，整篇讀完";
const PART_CHARS = 20_000; // 和 legacy_vault.py 的 FULL_TEXT_PART_CHARS 一樣

/** 這一輪每次問模型時，最後一則的文字：第一次是使用者的話，之後依序是每個工具結果。 */
async function turnTexts(request: string): Promise<string[]> {
  return (await modelCalls()).filter((call) => call.turnText.includes(request)).map((call) => call.lastText);
}

/** 一段裡的訊息文字：界線裡先是一行說明、一行時間與對話標題，其餘都是。 */
function partText(result: string): string {
  const inside = /<historical_data source="chat_conversation" trust="untrusted">\n.+\n.+」\n([\s\S]*)\n<\/historical_data>/;
  return result.match(inside)?.[1] ?? "";
}

test("以前寫的很長的訊息：靈魂查到之後分段讀到最後一句，別的靈魂拿同一個編號讀不到", async ({ page }, info) => {
  const admin = await adminLogin();
  await disableHooks(admin);
  await createSoul(admin, SOUL, ["memory_tools"]);
  await createSoul(admin, OTHER_SOUL, ["memory_tools"]);
  await createChat(admin, { id: OLD_CHAT, title: "以前的對話", agentId: SOUL });
  await resetRecorders();
  await loginInBrowser(page);
  await clickChatInList(page, "以前的對話");
  // 直接填進輸入框：一次貼上這麼長會收成附件，內容不在訊息文字裡，查不到
  await sendMessage(page, OLD_MESSAGE);
  await expect(page.getByText(FAKE_TEXT_REPLY)).toBeVisible();
  await expect.poll(async () => (await savedMessages(admin, OLD_CHAT)).map((message) => message.content))
    .toEqual([OLD_MESSAGE, FAKE_TEXT_REPLY]);

  // 新的對話：開頭帶給模型的內容裡沒有那一句，只能自己去讀
  await newChatWith(page, SOUL);
  await sendMessage(page, REQUEST);
  await replyShown(page);
  await shot(page, info, "read");
  const [opening] = (await modelCalls()).filter((call) => call.turnText.includes(REQUEST));
  expect(opening.allText).not.toContain(OLD_MESSAGE_TAIL);
  const [, listing, first, second, ...more] = await turnTexts(REQUEST);
  expect(more).toEqual([]);
  expect(listing).toContain('<historical_data source="conversation_search" trust="untrusted">');
  expect(listing).toContain(OLD_MESSAGE_TOPIC);
  expect(listing).not.toContain(OLD_MESSAGE_TAIL);
  const ref = listing.match(/message_ref=([0-9a-f]{16})/)?.[1] ?? "";
  expect(listing).toContain(`（全文 ${OLD_MESSAGE.length} 字，message_ref=${ref}）`);

  expect(partText(first)).toHaveLength(PART_CHARS);
  expect(partText(second)).toContain(OLD_MESSAGE_TAIL);
  expect(partText(first) + partText(second)).toBe(OLD_MESSAGE);

  await newChatWith(page, OTHER_SOUL);
  await sendMessage(page, readOldMessageRequest(ref));
  await expect.poll(async () => (await turnTexts(ref)).length).toBe(2);
  await replyShown(page);
  const others = (await modelCalls()).filter((call) => call.turnText.includes(ref));
  expect(others[1].lastText).toContain('"error_class": "resource_not_found"');
  expect(others[1].lastText).toContain("None of the messages you can search has that message_ref.");
  for (const call of others) {
    expect(call.allText).not.toContain(OLD_MESSAGE_TOPIC);
    expect(call.allText).not.toContain(OLD_MESSAGE_TAIL);
  }
  await shot(page, info, "other-soul");
});

const WHOLE_SOUL = "WholeSoul";
const WHOLE_CHAT = "whole-message-chat";
const WHOLE_FOLDER = "workspace/whole-message-project";
const SEED_EPOCH_MS = 1_790_000_000_000; // 固定的過去時間：清單照它排，截圖上也不是 1970 年
// 存在對話裡的一步最多 2,000 字；中間這個記號只有完整紀錄裡才有（和 turn-records.spec.ts 同一種檔）
const FILE_TEXT = `${"頭".repeat(3_000)}${MIDDLE_MARK}${"尾".repeat(3_000)}`;
const ATTACHED = "E2E-ATTACHED-WORDS";
const READ_STEPS = "E2E_SEQ_READ_STEPS:go 上次那個檔案裡寫了什麼";
const READ_BESIDE = "E2E_SEQ_READ_BESIDE:go 我那時候附了什麼給你";
const READ_LATE = "E2E_SEQ_READ_LATE:go 你上次回我的時候，我有補充什麼嗎";
const FIND_WORDS = "E2E_SEQ_FIND_WORDS:go 我只記得檔案中間有一個記號，是哪一次";
const FIND_LATE = "E2E_SEQ_FIND_LATE:go 我是不是說過先別寄";

test.afterEach(async () => { await releaseModel(); });

/** 回覆出現了。整句相同才算：它拿同一句話去搜尋時，那一步也寫著這句話，會比回覆先出現。 */
async function replyShown(page: Page): Promise<void> {
  await expect(page.getByText(FAKE_AFTER_TOOL_REPLY, { exact: true })).toBeVisible();
}

/** 新的對話裡請靈魂去查；回傳這一輪每個工具結果。 */
async function askInNewChat(page: Page, soul: string, request: string): Promise<string[]> {
  await newChatWith(page, soul);
  await sendMessage(page, request);
  await replyShown(page);
  const [, ...results] = await turnTexts(request);
  return results;
}

/** 打開倒數第幾個工具的結果：主人看得到靈魂讀了什麼。換版面會重新掛上、又收起來，沒打開才按。 */
async function openResult(page: Page, words: string | RegExp, fromEnd: number): Promise<void> {
  const card = page.getByTestId("tool-group-row").nth(-fromEnd);
  const result = card.getByText(words);
  const buttons = card.getByRole("button");
  if ((await buttons.first().getAttribute("aria-expanded")) !== "true") await buttons.first().click();
  if ((await result.count()) === 0) await buttons.nth(1).click();
  await expect(result).toBeVisible();
}

/** 淺色、深色、手機 375 寬各一張：畫面沒有改，結果變長也不能把版面撐開。 */
async function lookAt(page: Page, info: TestInfo, step: string, words: RegExp, fromEnd = 1): Promise<void> {
  await openResult(page, words, fromEnd);
  for (const theme of ["light", "dark"]) {
    await page.evaluate((newValue) => window.dispatchEvent(new StorageEvent("storage", { key: "touka_theme_mode", newValue })), theme);
    await expect(page.locator("html")).toHaveClass(new RegExp(`(^| )${theme}( |$)`));
    await shot(page, info, `${step}-${theme}`);
  }
  await page.setViewportSize({ width: 375, height: 812 });
  await expect(page.getByRole("dialog")).toBeVisible(); // 對話清單的抽屜
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await openResult(page, words, fromEnd);
  expect(await page.evaluate(() => [document.documentElement, ...document.querySelectorAll("[data-virtuoso-scroller]")]
    .filter((element) => element.scrollWidth > element.clientWidth + 1).length)).toBe(0);
  await shot(page, info, `${step}-dark-phone-375`);
  await page.setViewportSize({ width: 1280, height: 720 });
}

test("一則裡的附件與工具結果，網頁關著做的也讀得到全文，用裡面的字也找得到", async ({ page }, info) => {
  const admin = await adminLogin();
  await disableHooks(admin);
  const repo = new SandboxRepo(WHOLE_FOLDER);
  fs.writeFileSync(path.join(repo.root, "big.txt"), `${FILE_TEXT}\n`);
  await createProject(admin, "whole-message-project", "讀全文的專案", WHOLE_FOLDER);
  await createSoul(admin, WHOLE_SOUL, ["read", "memory_tools"]);
  await createSoul(admin, "WholeNeighborSoul", ["memory_tools"]);
  await createChat(admin, {
    id: WHOLE_CHAT, title: "關著網頁做完的", agentId: WHOLE_SOUL, projectId: "whole-message-project", updatedAt: SEED_EPOCH_MS,
  });
  await resetRecorders();
  await loginInBrowser(page);
  await clickChatInList(page, "關著網頁做完的");
  await page.locator('input[type="file"]').setInputFiles({ name: "note.txt", mimeType: "text/plain", buffer: Buffer.from(ATTACHED) });
  await expect(page.getByText("note.txt")).toBeVisible();
  await holdModelCall(2); // 讀完第一次就停住：剩下兩步在網頁關掉以後才做
  await sendMessage(page, `E2E_SEQ_FILL_CONTEXT:go ${OLD_ERRAND}`);
  await modelHolding();
  await page.goto("about:blank");
  await releaseModel();
  const replyIn = async () => (await savedMessages(admin, WHOLE_CHAT)).find((message) => message.role === "assistant");
  await expect.poll(async () => (await replyIn())?.content ?? "").toContain(FAKE_AFTER_TOOL_REPLY);
  // 對照：對話裡存的只有縮短過的，讀得到全文是因為另外有完整紀錄
  const reply = await replyIn();
  expect(reply?.steps).toHaveLength(3);
  expect(JSON.stringify(reply)).not.toContain(MIDDLE_MARK);

  await page.goto("/");
  await composer(page).waitFor();
  // 先問這個：下面新對話的回覆也是同一句話，晚做會先查到它
  const [found, whole, ...more] = await askInNewChat(page, WHOLE_SOUL, READ_STEPS);
  expect(more).toEqual([]);
  expect(found).toContain("加 around=3 改看它前後各 3 則");
  expect(found).not.toContain(MIDDLE_MARK);
  expect(whole).toContain("｜工具 3：read〕");
  expect(whole.split(MIDDLE_MARK)).toHaveLength(4); // 三步都是全文
  expect(whole).not.toContain("可能縮短過");
  await lookAt(page, info, "steps", /｜目錄〕工具 1：read/);

  const [, near, his] = await askInNewChat(page, WHOLE_SOUL, READ_BESIDE);
  expect(near).toContain("你指的是第 1 則；前面列了 0 則、後面 1 則");
  expect(near).toMatch(new RegExp(`1\\. .+\\[使用者\\].+\\n.*${OLD_ERRAND}」（附件 ${ATTACHED.length} 字，message_ref=`));
  expect(near).toContain(FAKE_AFTER_TOOL_REPLY);
  expect(his).toContain("｜附件 1：note.txt〕");
  expect(his).toContain(ATTACHED);

  // 只記得檔案裡的字：訊息文字裡沒有，從工具結果找到同一則。上面讀過全文的那段對話不算
  const [hit, read, ...rest] = await askInNewChat(page, WHOLE_SOUL, FIND_WORDS);
  expect(rest).toEqual([]);
  expect(hit).toContain("對話的文字裡沒有這串字。");
  expect(hit).toContain("這串字在下面 1 則的附件、插話、工具結果或沒走的版本裡");
  expect(hit).toMatch(new RegExp(`對話「關著網頁做完的」（工具：read）\\n.*頭${MIDDLE_MARK}尾`));
  expect(read.split(MIDDLE_MARK)).toHaveLength(4);
  await lookAt(page, info, "found", /這串字在下面 1 則/, 2);

  await resetRecorders(); // 問的是同一句話，前一個靈魂拿到的不能混進來
  const others = await askInNewChat(page, "WholeNeighborSoul", FIND_WORDS);
  expect(others).toHaveLength(2);
  expect(others[0]).toContain("沒有符合的對話。");
  expect(others.join()).not.toContain(MIDDLE_MARK);
});

test("沒送達的補充：靈魂自己去讀、去找那一則時看得到，寫明當時沒有送到", async ({ page }, info) => {
  const admin = await adminLogin();
  await disableHooks(admin);
  await createSoul(admin, "LateWordsSoul", ["memory_tools"]);
  const chats = [["late-words-chat", "來不及送到的"], ["late-words-other", "切過去等的"]];
  for (const [id, title] of chats) await createChat(admin, { id, title, agentId: "LateWordsSoul", updatedAt: SEED_EPOCH_MS });
  await resetRecorders();
  await loginInBrowser(page);
  await clickChatInList(page, "來不及送到的");
  await sendHeld(page);
  await page.locator("textarea").fill(LATE_WORDS); // 回覆中的提示字和平常不一樣，所以不用提示字找
  await page.locator("textarea").press("Enter");
  await expect(page.getByRole("list", { name: "排隊中的補充" })).toContainText(LATE_WORDS);
  await clickChatInList(page, "切過去等的");
  await releaseModel();
  await expect.poll(async () => JSON.stringify(await savedMessages(admin, "late-words-chat"))).toContain("undelivered");

  const [found, whole] = await askInNewChat(page, "LateWordsSoul", READ_LATE);
  expect(found).not.toContain(LATE_WORDS);
  expect(whole).toContain(`｜他說了、但當時沒有送到你的話 1〕\n${LATE_WORDS}`);
  expect(whole).not.toContain("本回合中使用者補充");
  await lookAt(page, info, "late", /當時沒有送到你的話 1〕/);

  const [hit] = await askInNewChat(page, "LateWordsSoul", FIND_LATE);
  expect(hit).toMatch(new RegExp(`（他說了、但當時沒有送到你的話）\\n.*「…${LATE_WORDS}…」`));
  await lookAt(page, info, "late-found", /這串字在下面 1 則/);
});
