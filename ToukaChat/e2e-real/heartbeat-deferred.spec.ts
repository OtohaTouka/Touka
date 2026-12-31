import fs from "node:fs";
import path from "node:path";
import { expect, test, type Locator, type Page, type TestInfo } from "@playwright/test";
import { newSoulAccount, PASSWORD, seedChats } from "./lib/activity";
import { adminLogin, awakenSoulOf, createProject, createSoul, disableHooks, savedMessages, waitForFinished, type SavedMessage } from "./lib/api";
import { ENV_SANDBOX_ROOT, FAKE_AFTER_TOOL_REPLY, FAKE_TEXT_REPLY, MODEL_HOLD_REQUEST } from "./lib/constants";
import { holdModelCall, modelCalls, modelHolding, moveToProjectSpace, receivedFor, releaseModel, resetRecorders } from "./lib/control";
import { BLOCK_REASON, hookUrl } from "./lib/hook_sink";
import { addHttpHook, clickChatInList, composer, enableHooks, expectNoSaveNotice, loginInBrowser, openChat, openHooksTab, reloadAndSettle, saveHooks, sendMessage, shot } from "./lib/ui";

// 心跳到的時候這段對話有一輪在跑：什麼都不寫，那一輪收尾之後自己跑；人那一則的步驟還在。
// 那一輪被 hook 擋下時，先等畫面把那一則從對話拿掉再跑。
// 心跳做到一半你說了話：先接你的，做到的留在你那句前面，剩下的之後做完。你那句還在路上、或你按了停止時
// 心跳剛好做完：你那句照樣有回覆，也存得進去；只貼一張圖、沒有打字的也一樣。
// 專案對話的心跳看得到專案說明與專案自己的 AGENTS.md（ADR-0393）。
// 有心跳在等時，回你話的那一輪知道它之後會自己做完；心跳知道這次最多幾個工具輪（ADR-0316）。

const PROMPT = "實際驗證：排到這一輪之後的心跳";
const WORK_WAITS = "Heartbeat work may be waiting in this conversation";

let adminToken = "";

test.beforeAll(async () => {
  adminToken = await adminLogin();
});

test.afterEach(async () => {
  await releaseModel();
});

/** 照順序的那條線（從最後寫的往回走）。 */
function line(saved: SavedMessage[]): SavedMessage[] {
  const byId = new Map(saved.map((message) => [message.id, message]));
  const parents = new Set(saved.map((message) => message.parentId));
  const path_: SavedMessage[] = [];
  for (let at = saved.find((message) => !parents.has(message.id)); at; at = byId.get(at.parentId ?? "")) path_.unshift(at);
  return path_;
}

/** 三張：淺色、深色、手機寬。只在沒有回覆在跑時用：收起抽屜按的 Esc 在回覆中是停止。 */
async function shots(page: Page, info: TestInfo, step: string, focus?: Locator): Promise<void> {
  for (const theme of ["light", "dark"]) {
    await page.evaluate((newValue) => window.dispatchEvent(new StorageEvent("storage", { key: "touka_theme_mode", newValue })), theme);
    await expect(page.locator("html")).toHaveClass(new RegExp(`(^| )${theme}( |$)`));
    await shot(page, info, `${step}-${theme}`, focus);
  }
  await page.setViewportSize({ width: 375, height: 812 });
  await expect(page.getByRole("dialog")).toBeVisible(); // 對話清單的抽屜
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(async () => {
    if (focus) { // 換成手機版面會捲回最後，要看的那一行在上面
      await page.getByRole("main").hover();
      await page.mouse.wheel(0, -5_000);
    }
    await expect(focus ?? page.getByRole("main").getByText(FAKE_TEXT_REPLY, { exact: true }).first()).toBeVisible({ timeout: 2_000 });
  }).toPass({ timeout: 30_000 });
  await shot(page, info, `${step}-phone`, focus);
}

test("人的一輪還在跑時叫醒：先不寫，那一輪收尾之後自己跑，人那一則的步驟還在", async ({ page }, info) => {
  const id = "deferred-a";
  const soul = "DeferSoul";
  const { email, token } = await newSoulAccount(adminToken, "deferred", [soul]);
  await seedChats(token, [{ id, title: "延後甲", agentId: soul, updatedAt: 1 }]);
  await loginInBrowser(page, email, PASSWORD);
  await clickChatInList(page, "延後甲");
  await resetRecorders();
  await holdModelCall(2); // 第一次叫工具，第二次（工具做完之後）扣住

  await sendMessage(page, "E2E_CALL_READ:deferred-note.txt");
  await modelHolding();
  const before = await savedMessages(token, id);
  const answer = await awakenSoulOf(soul, { sessionId: id, initPrompt: PROMPT });
  expect(answer).toMatchObject({ status: "deferred", session_id: id });
  expect(await savedMessages(token, id)).toEqual(before);
  expect(JSON.stringify(before)).not.toContain(PROMPT);
  await shot(page, info, "waiting");

  await releaseModel();
  await waitForFinished(token, id); // 沒有再按、沒有再叫：自己跑的
  const saved = line(await savedMessages(token, id));
  expect(saved.map((message) => message.role)).toEqual(["user", "assistant", "user", "assistant"]);
  const [, mine, prompt, pulse] = saved;
  expect(mine.content).toContain(FAKE_AFTER_TOOL_REPLY);
  expect(mine.steps).toHaveLength(1);
  expect(mine.interrupted ?? false).toBe(false);
  expect(prompt.content).toContain(PROMPT);
  expect(prompt.content).toMatch(/原本是 \d\d:\d\d，那時這段對話有一輪在跑，延到現在。/);
  expect(pulse.content).toBe(FAKE_TEXT_REPLY);
  // 畫面自己跟上，不用按 F5
  await expect(page.getByRole("main").getByText(FAKE_TEXT_REPLY, { exact: true }).first()).toBeVisible();
  await expectNoSaveNotice(page);
  await shots(page, info, "after");
});

/** AI 還在回的時候補一句：排在輸入框上面。 */
async function queueWords(page: Page, words: string): Promise<void> {
  const box = page.locator("textarea"); // 回覆中的提示字和平常不一樣，所以不用提示字找
  await box.fill(words);
  await box.press("Enter");
  await expect(page.getByRole("list", { name: "排隊中的補充" })).toContainText(words);
}

test("排隊的下一句碰上在等的心跳：下一句和它的回覆先存好，心跳才寫；重新整理後還在", async ({ page }, info) => {
  const id = "deferred-queued";
  const soul = "DeferQueuedSoul";
  const { email, token } = await newSoulAccount(adminToken, "deferred-queued", [soul]);
  await seedChats(token, [{ id, title: "排了下一句", agentId: soul, updatedAt: 1 }]);
  await loginInBrowser(page, email, PASSWORD);
  await clickChatInList(page, "排了下一句");
  await resetRecorders();
  await holdModelCall(1);

  await sendMessage(page, "第一句在這裡");
  await modelHolding();
  await queueWords(page, "第二句接著說");
  expect(await awakenSoulOf(soul, { sessionId: id, initPrompt: PROMPT })).toMatchObject({ status: "deferred", session_id: id });
  await releaseModel();
  await waitForFinished(token, id);

  const saved = line(await savedMessages(token, id));
  expect(saved.map((message) => message.role)).toEqual(["user", "assistant", "user", "assistant", "user", "assistant"]);
  expect(saved.map((message) => message.content).slice(0, 4)).toEqual(["第一句在這裡", FAKE_TEXT_REPLY, "第二句接著說", FAKE_TEXT_REPLY]);
  expect(saved[4].content).toContain(PROMPT);
  await expectNoSaveNotice(page);
  await reloadAndSettle(page);
  await clickChatInList(page, "排了下一句");
  await page.getByRole("button", { name: "跳到第 2 則：第二句接著說" }).click(); // 捲出去的不在畫面上
  await expect(page.getByRole("main").getByText("第二句接著說", { exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: /^跳到第 3 則：.*實際驗證：排到這一輪之後的心跳/ })).toBeVisible();
  await expectNoSaveNotice(page);
  await shots(page, info, "queued");
});

test("心跳做到一半你說了話：先接你的，做到的留在你那句前面，剩下的之後做完", async ({ page }, info) => {
  const id = "deferred-person-first";
  const soul = "DeferPersonSoul";
  const { email, token } = await newSoulAccount(adminToken, "deferred-person", [soul]);
  await seedChats(token, [{ id, title: "做到一半說話", agentId: soul, updatedAt: 1 }]);
  await loginInBrowser(page, email, PASSWORD);
  await clickChatInList(page, "做到一半說話");
  await page.waitForLoadState("networkidle");
  await page.route("**/v1/ui/activity**", (route) => route.abort()); // 這一頁還不知道心跳來過
  await resetRecorders();
  await holdModelCall(2); // 心跳讀完一次、還要讀第二次時扣住

  await awakenSoulOf(soul, { sessionId: id, initPrompt: `E2E_SEQ_READ_TWICE:once ${PROMPT}` });
  await modelHolding();
  await sendMessage(page, "我先問一句");
  await expect.poll(async () => line(await savedMessages(token, id)).map((message) => message.role)).toEqual(["user", "user", "assistant"]);
  await expect(page.getByRole("main").getByText("我先問一句", { exact: true })).toBeVisible();
  await expectNoSaveNotice(page); // 存得進去：接在心跳的提示後面
  await modelHolding(); // 你的回完了，心跳還扣著

  await page.unroute("**/v1/ui/activity**");
  await releaseModel();
  // 做到的先接回去，剩下的接著跑完
  await expect.poll(async () => line(await savedMessages(token, id)).map((message) => message.role))
    .toEqual(["user", "assistant", "user", "assistant", "user", "assistant"]);
  const saved = line(await savedMessages(token, id)) as (SavedMessage & { notices?: { kind: string }[] })[];
  const [prompt, done, words, reply, nudge, rest] = saved;
  expect(prompt.content).toContain(PROMPT);
  expect(done.steps).toHaveLength(1);
  // 接回的那則存的是開始的時間；圖有沒有「之後改過」看步驟做完的時間（ADR-0392）
  expect((done.steps![0] as { finishedAt: number }).finishedAt).toBeGreaterThan(done.timestamp!);
  expect(done.notices?.map((notice) => notice.kind)).toContain("person_first");
  expect(words.content).toBe("我先問一句");
  expect(reply.content).toBe(FAKE_TEXT_REPLY);
  expect(nudge.content).toContain("請繼續"); // 沒做完的那個再跑一次
  expect(rest.content).toBe(FAKE_TEXT_REPLY);

  await sendMessage(page, "再說一句");
  await expect.poll(async () => line(await savedMessages(token, id)).slice(6).map((message) => message.role)).toEqual(["user", "assistant"]);
  const calls = (await modelCalls()).filter((call) => !call.reviewer);
  const heard = (words: string) => calls.find((call) => call.lastText.includes(words))?.lastText ?? "";
  expect(calls[0].lastText).toMatch(/- Pulse 1 of 1, at most \d+ tool rounds in this pulse/);
  expect(heard("我先問一句")).toContain(WORK_WAITS);
  expect(heard("再說一句")).toContain("<continuity>");
  expect(heard("再說一句")).not.toContain(WORK_WAITS); // 都做完了
  await expectNoSaveNotice(page);
  await reloadAndSettle(page);
  await clickChatInList(page, "做到一半說話");
  await expectNoSaveNotice(page);
  await page.getByRole("button", { name: /^跳到第 1 則：/ }).click();
  const noticed = page.getByRole("separator").getByText("先回這裡的訊息，剩下的之後再做。");
  await expect(noticed).toBeVisible();
  await shots(page, info, "person-first", noticed);
});

/** 心跳跑著、模型扣住，這段對話開在畫面上，看得到心跳的提示。 */
async function heartbeatHeld(page: Page, id: string, title: string, soul: string): Promise<string> {
  const { email, token } = await newSoulAccount(adminToken, id, [soul]);
  await seedChats(token, [{ id, title, agentId: soul, updatedAt: 1 }]);
  await loginInBrowser(page, email, PASSWORD);
  await clickChatInList(page, title);
  await resetRecorders();
  await holdModelCall(1);
  await awakenSoulOf(soul, { sessionId: id, initPrompt: PROMPT });
  await modelHolding();
  await expect(page.getByRole("main").getByText(PROMPT)).toBeVisible();
  return token;
}

/** 接著送出的那一則：畫面先存好，心跳做完了，請求才到伺服器。回傳伺服器每次怎麼回。 */
async function endsWhileOnItsWay(page: Page, token: string, id: string): Promise<number[]> {
  const isChat = (url: URL) => url.pathname.endsWith("/messages") || url.pathname.endsWith("/chat/completions");
  const answers: number[] = [];
  page.on("response", (response) => {
    if (isChat(new URL(response.url())) && response.request().method() === "POST") answers.push(response.status());
  });
  await page.route(isChat, async (route) => {
    if (route.request().method() === "POST") { // 你那句已經存好；心跳做完了才讓請求走
      await releaseModel();
      await waitForFinished(token, id);
    }
    await route.fallback();
  });
  return answers;
}

test("你那句存好、請求還在路上時心跳剛好做完：照樣有回覆，做到的排在前面", async ({ page }) => {
  const id = "deferred-on-its-way";
  const token = await heartbeatHeld(page, id, "還在路上的那句", "DeferOnWaySoul");
  const answers = await endsWhileOnItsWay(page, token, id);
  await sendMessage(page, "這句還在路上");
  await expect.poll(async () => line(await savedMessages(token, id)).map((message) => message.role))
    .toEqual(["user", "assistant", "user", "assistant"]);
  const saved = line(await savedMessages(token, id));
  expect(saved[0].content).toContain(PROMPT);
  expect(saved.slice(1).map((message) => message.content)).toEqual([FAKE_TEXT_REPLY, "這句還在路上", FAKE_TEXT_REPLY]);
  expect(answers).toEqual([200]);
  await expectNoSaveNotice(page);
});

test("只貼一張圖、沒有打字，請求還在路上時心跳剛好做完：一樣有回覆", async ({ page }, info) => {
  const id = "deferred-only-a-picture";
  const token = await heartbeatHeld(page, id, "只貼了一張圖", "DeferPictureSoul");
  const buffer = await page.screenshot({ clip: { x: 0, y: 0, width: 320, height: 200 } });
  await page.locator('input[type="file"]').setInputFiles({ name: "only-this.png", mimeType: "image/png", buffer });
  await expect(page.getByAltText("preview")).toBeVisible();
  const answers = await endsWhileOnItsWay(page, token, id);
  await composer(page).press("Enter");
  await expect.poll(async () => line(await savedMessages(token, id)).map((message) => message.role))
    .toEqual(["user", "assistant", "user", "assistant"]);
  const [prompt, done, picture, reply] = line(await savedMessages(token, id)) as (SavedMessage & { attachment?: { type: string } })[];
  expect(prompt.content).toContain(PROMPT);
  expect([done.content, picture.content, reply.content]).toEqual([FAKE_TEXT_REPLY, "", FAKE_TEXT_REPLY]);
  expect(picture.attachment?.type).toBe("image");
  expect(answers).toEqual([200]);
  await expectNoSaveNotice(page);
  await expect(page.getByText("連線錯誤")).toHaveCount(0);
  await expect(page.getByRole("main").getByAltText("Uploaded")).toBeVisible();
  await shots(page, info, "picture");
});

test("心跳在跑時對自己的回覆按停止：存得進去，下一句也送得出去", async ({ page }) => {
  const id = "deferred-then-stopped";
  const token = await heartbeatHeld(page, id, "按了停止的那句", "DeferStoppedSoul");
  await sendMessage(page, MODEL_HOLD_REQUEST);
  await modelHolding(2);
  const before = (await savedMessages(token, id)).length;
  let held = 0;
  await page.route(/\/v1\/ui\/sessions(\/|$|\?)/, async (route) => {
    const request = route.request();
    if (["PUT", "POST", "PATCH"].includes(request.method()) && !request.url().includes("/stop") && !held) {
      held += 1; // 做到的先接回去，畫面的這一份才到
      await expect.poll(async () => (await savedMessages(token, id)).length).toBeGreaterThan(before);
    }
    await route.fallback();
  });
  await page.getByTitle("停止", { exact: true }).click();
  await releaseModel();
  const roles = async () => line(await savedMessages(token, id)).map((message) => message.role);
  await expect.poll(roles).toEqual(["user", "assistant", "user", "assistant"]);
  expect(held).toBe(1);
  await expectNoSaveNotice(page);

  await sendMessage(page, "停了之後再說一句");
  await expect.poll(roles).toEqual(["user", "assistant", "user", "assistant", "user", "assistant"]);
  expect(line(await savedMessages(token, id)).at(-2)?.content).toBe("停了之後再說一句");
  await expectNoSaveNotice(page);
});

test("訊息被 hook 擋下時有心跳在等：畫面先拿掉那一則，心跳才開跑", async ({ page }, info) => {
  const id = "deferred-blocked";
  const soul = "DeferBlockedSoul";
  const marker = "這句被擋下，心跳不該讀到";
  await createSoul(adminToken, soul);
  await seedChats(adminToken, [{ id, title: "擋下的那句", agentId: soul, updatedAt: 1 }]);
  await loginInBrowser(page);
  await openHooksTab(page);
  await enableHooks(page);
  await addHttpHook(page, "UserPromptSubmit", { url: hookUrl("block_prompt_slowly"), name: "e2e-slow-block" });
  await saveHooks(page);
  try {
    await openChat(page);
    await clickChatInList(page, "擋下的那句");
    await resetRecorders();
    await sendMessage(page, marker);
    await expect.poll(async () => (await receivedFor("UserPromptSubmit")).length).toBe(1);
    expect(await awakenSoulOf(soul, { sessionId: id, initPrompt: PROMPT })).toMatchObject({ status: "deferred" });
    await expect(page.getByText(BLOCK_REASON).first()).toBeVisible();
    await waitForFinished(adminToken, id);
  } finally {
    await disableHooks(adminToken);
  }
  const saved = line(await savedMessages(adminToken, id));
  expect(saved.map((message) => message.role)).toEqual(["user", "assistant"]);
  expect(saved[0].content).toContain(PROMPT);
  expect(JSON.stringify(await savedMessages(adminToken, id))).not.toContain(marker);
  const calls = (await modelCalls()).filter((call) => !call.reviewer);
  expect(calls).toHaveLength(1);
  expect(calls[0].allText).not.toContain(marker);
  await expect(page.getByRole("main").getByText(FAKE_TEXT_REPLY, { exact: true }).first()).toBeVisible();
  await expectNoSaveNotice(page);
  await shots(page, info, "blocked");
});

test("專案對話的心跳：送給模型的有專案說明與專案自己的規則", async ({ page }, info) => {
  const id = "deferred-project-chat";
  const project = "deferred-project";
  const soul = "DeferProjectSoul";
  // 沙盒的位置一般帳號的靈魂不能用，所以對話、專案、靈魂都是管理員自己的
  await createSoul(adminToken, soul);
  await createProject(adminToken, project, "心跳看得到的專案");
  moveToProjectSpace(project);
  const folder = path.join(process.env[ENV_SANDBOX_ROOT] ?? "", "workspace", "touka-projects", project);
  fs.writeFileSync(path.join(folder, "AGENTS.md"), "E2E-HEARTBEAT-RULE\n");
  await seedChats(adminToken, [{ id, title: "專案的心跳", agentId: soul, projectId: project, updatedAt: 1 }]);
  await resetRecorders();

  await awakenSoulOf(soul, { sessionId: id, initPrompt: PROMPT });
  await waitForFinished(adminToken, id);
  const [sent] = (await modelCalls()).filter((call) => !call.reviewer);
  expect(sent.allText).toContain("心跳看得到的專案");
  expect(sent.allText.match(/E2E-HEARTBEAT-RULE/g)).toHaveLength(1);
  expect(sent.allText).toContain("Nobody is present in this run, so commands cannot run in this project");
  expect(sent.lastText).toContain("this conversation's project context is included");

  await loginInBrowser(page);
  await clickChatInList(page, "專案的心跳");
  await expect(page.getByRole("main").getByText(FAKE_TEXT_REPLY, { exact: true }).first()).toBeVisible();
  await shot(page, info, "project");
});
