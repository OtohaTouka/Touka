import { expect, test, type Page } from "@playwright/test";
import { adminLogin, createChat, createSoul, disableHooks, savedMessages, setTurnCap } from "./lib/api";
import {
  FAKE_BEFORE_TOOL_TEXT, FAKE_CUT_REPLY, FAKE_TEXT_REPLY, MISSING_FILE, MODEL_LENGTH_REQUEST, readRequest,
} from "./lib/constants";
import { modelCalls, resetRecorders } from "./lib/control";
import { clickChatInList, composer, loginInBrowser, openSideMenu, sendMessage, shot } from "./lib/ui";

// ADR-0372：一輪花到上限就停在下一次送出之前，做過的事與原因留著，按「繼續」接著做；純文字寫到輸出上限
// 先自動接著寫 3 次（ADR-0373），還是沒寫完才提示。12 小時與緩衝滿用 pytest 驗（真的等不了）。上限是全域設定，跑完一定還原。

const DEFAULT_CAP = { enabled: true, max_cost_usd: 5 };
const TINY_CAP = 0.00001; // 假模型每次約 US$0.000018：做完一步就到
const STOPPED = "這一輪的花費到了上限，先停在這裡";
const CUT_OFF = "回覆到了模型一次能寫的長度上限，後面被截斷。";

let admin = "";

test.beforeEach(async () => {
  admin = await adminLogin();
  await disableHooks(admin);
  await resetRecorders();
});

test.afterEach(async () => {
  await setTurnCap(admin, DEFAULT_CAP);
});

/** 走設定頁改一輪花費上限並存檔，再回到對話。 */
async function capInSettings(page: Page, amount: number, info?: Parameters<typeof shot>[1]): Promise<void> {
  await openSideMenu(page);
  await page.getByRole("menuitem", { name: "設定", exact: true }).click();
  await page.getByText("系統管理", { exact: true }).first().click();
  await page.getByText("安全設定", { exact: true }).first().click();
  const field = page.getByLabel("一輪最多花（USD）");
  await field.fill(String(amount));
  if (info) await shot(page, info, "settings", field);
  const saved = page.waitForResponse((response) => response.url().endsWith("/v1/autonomy") && response.request().method() === "POST");
  await page.locator("section").filter({ has: field }).getByRole("button", { name: /儲存/ }).click();
  expect((await saved).status()).toBe(200);
  await page.goto("/?view=chat");
  await composer(page).waitFor();
}

test("花到上限：做完手上這一步才停，寫明原因與金額，重新整理後還在，調高後按「繼續」做完", async ({ page }, info) => {
  const chat = "花到上限的對話";
  const id = "turn-cap-chat";
  await createSoul(admin, "TurnCapSoul");
  await createChat(admin, { id, title: chat, agentId: "TurnCapSoul" });
  await loginInBrowser(page);
  await capInSettings(page, TINY_CAP, info);
  await clickChatInList(page, chat);

  await sendMessage(page, readRequest(MISSING_FILE));
  const notice = page.getByRole("status").filter({ hasText: STOPPED });
  await expect(notice).toBeVisible();
  await expect(notice).toContainText("這一輪花了 $0.000018，上限是 $0.00001。");
  await expect(notice).toContainText("這個模型的價格是估的");
  await expect(page.getByTestId("agent-activity-strip").last()).toContainText("本輪合計 $0.000018／$0.00001");
  await expect(page.getByTitle("停止", { exact: true })).toHaveCount(0);
  // 付過錢的那一步工具照跑完；之後沒有再送
  const turns = (await modelCalls()).filter((call) => !call.reviewer);
  expect(turns).toHaveLength(1);
  const cut = (await savedMessages(admin, id)).find((message) => message.role === "assistant");
  expect(cut).toMatchObject({ interrupted: true, generationFailed: true, endedBy: "turn_spend_cap" });
  expect(cut?.steps).toMatchObject([{ tool: "read", status: "error" }]);
  await shot(page, info, "stopped", notice);

  await page.reload();
  await clickChatInList(page, chat);
  await expect(notice).toBeVisible();
  await expect(page.getByText(FAKE_BEFORE_TOOL_TEXT)).toBeVisible();
  await shot(page, info, "after-reload", notice);

  await setTurnCap(admin, DEFAULT_CAP);
  await page.getByRole("button", { name: "繼續", exact: true }).click();
  await expect(page.getByText(FAKE_TEXT_REPLY)).toBeVisible();
  await expect(page.getByRole("button", { name: "繼續", exact: true })).toHaveCount(0);
  await expect(page.getByTestId("agent-activity-strip").last()).toContainText("／$5.00");
  // 模型看得到上一輪做過的那一步
  const resumed = (await modelCalls()).filter((call) => !call.reviewer).at(-1);
  expect(resumed?.allText).toContain("〔工具紀錄");
  expect(resumed?.allText).toContain(MISSING_FILE);
  await shot(page, info, "continued");
});

test("純文字一直寫到輸出上限：接著寫 3 次後提示後面沒寫完，重新整理後還在", async ({ page }, info) => {
  const chat = "被截斷的回覆";
  await createSoul(admin, "CutReplySoul");
  await createChat(admin, { id: "output-truncated-chat", title: chat, agentId: "CutReplySoul" });
  await loginInBrowser(page);
  await clickChatInList(page, chat);

  await sendMessage(page, MODEL_LENGTH_REQUEST);
  await expect(page.getByText(FAKE_CUT_REPLY.repeat(4))).toBeVisible(); // 第一次加上接的 3 次，不掉字
  await expect(page.getByRole("separator").filter({ hasText: "自動接著寫（3/3）" })).toHaveCount(1);
  expect((await modelCalls()).length).toBe(4);
  const warning = page.getByTestId("turn-warning-list").getByText(CUT_OFF);
  await expect(warning).toHaveCount(1);
  await shot(page, info, "cut", warning);

  await page.reload();
  await clickChatInList(page, chat);
  await expect(warning).toHaveCount(1);
});
