import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { expect, test, type Browser, type Page } from "@playwright/test";
import { newSoulAccount, PASSWORD } from "./lib/activity";
import { adminLogin, createChat, createProject, createUser, switchWorkspace } from "./lib/api";
import { FAKE_AFTER_TOOL_REPLY, projectReadRequest, WEB_ORIGIN } from "./lib/constants";
import { modelCalls, resetRecorders } from "./lib/control";
import type { ModelCall } from "./lib/fake_model";
import { clickChatInList, loginInBrowser, sendMessage, shot } from "./lib/ui";

// 兩個一般帳號共同擁有一個靈魂：對話可以一起聊，對話綁的專案只有專案主人用得到（ADR-0377）。
// 別的案例的專案都是管理員建的，不核對主人；一般帳號用自己的專案也只有這裡會走到。

const SOUL = "SharedProjectSoul";
// 同一段對話，剛聊完的 10 分鐘內只有剛才開口的人能接著聊（完成的串流留著給他接回）：
// 所以甲聊自己的那段，乙接著聊另一段甲寫過、同一個專案的對話
const OWNER_CHAT = "甲在聊的對話";
const SHARED_CHAT = "一起聊的對話";
const PROJECT = "shared-conversation-project";
const SEED_EPOCH_MS = 1_790_000_000_000;
const OWNER_WORDS = "我把專案接在這段對話上了";

async function openAs(browser: Browser, email: string, chat: string): Promise<Page> {
  const context = await browser.newContext({ baseURL: WEB_ORIGIN, locale: "zh-TW" });
  const page = await context.newPage();
  await loginInBrowser(page, email, PASSWORD);
  await clickChatInList(page, chat);
  return page;
}

/** 送一則叫靈魂讀專案的檔，等這一輪收完；回傳模型收到的每一次請求（第二次帶著工具結果）。 */
async function readInChat(page: Page, file: string): Promise<ModelCall[]> {
  await resetRecorders();
  await sendMessage(page, projectReadRequest(file));
  await expect(page.locator("[data-index]").last()).toContainText(FAKE_AFTER_TOOL_REPLY);
  // 回答出現時這一輪還沒收完：「我先離開」那一列接著不見，上面的訊息往下移一列。剛好在按下和放開之間移，
  // 那一下就不算點到，而 Playwright 只核對按下的位置，照樣說點好了
  await expect(page.getByRole("button", { name: "傳送" })).toBeVisible();
  const calls = (await modelCalls()).filter((call) => !call.reviewer);
  expect(calls.map((call) => call.lastRole)).toEqual(["user", "tool"]);
  return calls;
}

// 一般帳號的專案要在工作區裡、又不能在 Touka 的資料底下；沙盒整個都是資料，所以工作區暫時換到另一個暫存資料夾
let admin: string;
let workspace: string;
let workspaceBefore: string;

test.beforeEach(async () => {
  admin = await adminLogin();
  workspace = fs.mkdtempSync(path.join(fs.realpathSync(os.tmpdir()), "touka-e2e-shared-"));
  workspaceBefore = await switchWorkspace(admin, workspace);
});

test.afterEach(async () => {
  await switchWorkspace(admin, workspaceBefore);
  fs.rmSync(workspace, { recursive: true, force: true });
});

test("共用的對話：專案主人那一輪讀得到專案的檔，另一位主人接著聊讀不到", async ({ browser }, info) => {
  const owner = await newSoulAccount(admin, "project-owner", [SOUL]);
  const guestEmail = "activity-project-guest@touka.io";
  await createUser(admin, guestEmail, PASSWORD, [SOUL]);
  const folder = path.join(workspace, PROJECT);
  fs.mkdirSync(folder);
  fs.writeFileSync(path.join(folder, "first.txt"), "E2E-FIRST-CONTENT\n");
  fs.writeFileSync(path.join(folder, "second.txt"), "E2E-SECOND-CONTENT\n");
  await createProject(owner.token, PROJECT, "甲的專案", folder);
  const chat = { agentId: SOUL, projectId: PROJECT, updatedAt: SEED_EPOCH_MS };
  await createChat(owner.token, { ...chat, id: "shared-project-owner-chat", title: OWNER_CHAT });
  await createChat(owner.token, {
    ...chat,
    id: "shared-project-shared-chat",
    title: SHARED_CHAT,
    messages: {
      currentId: "a1",
      messages: {
        u1: { id: "u1", parentId: null, childrenIds: ["a1"], role: "user", content: OWNER_WORDS, timestamp: 1 },
        a1: { id: "a1", parentId: "u1", childrenIds: [], role: "assistant", content: "好。", timestamp: 2 },
      },
    },
  });

  const ownerPage = await openAs(browser, owner.email, OWNER_CHAT);
  const [, ownerRead] = await readInChat(ownerPage, "first.txt");
  expect(ownerRead.lastText).toContain("E2E-FIRST-CONTENT");
  await shot(ownerPage, info, "owner-reads");

  const guestPage = await openAs(browser, guestEmail, SHARED_CHAT);
  // 對話照舊一起用：看得到甲寫的，也接得下去
  await expect(guestPage.getByText(OWNER_WORDS)).toBeVisible();
  const guestCalls = await readInChat(guestPage, "second.txt");
  expect(guestCalls[1].lastText).toContain("project_of_another_user");
  expect(guestCalls.map((call) => call.allText).join("\n")).not.toContain("E2E-SECOND-CONTENT");
  // 失敗的那一組會自己打開；點工具那一列，看得到原因
  await guestPage.getByText(/已調用：/).last().click();
  await expect(guestPage.getByText(/project belongs to another user/).first()).toBeVisible();
  await shot(guestPage, info, "guest-refused");

  // 主人的專案沒有受影響
  const [, ownerReadsAgain] = await readInChat(ownerPage, "second.txt");
  expect(ownerReadsAgain.lastText).toContain("E2E-SECOND-CONTENT");
  await shot(ownerPage, info, "owner-reads-again");
});
