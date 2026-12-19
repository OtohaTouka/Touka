import { expect, test } from "@playwright/test";
import { adminLogin, createChat, createProject, createSoul } from "./lib/api";
import {
  FAKE_AFTER_TOOL_REPLY,
  FAKE_TEXT_REPLY,
  projectWriteRequest,
  subagentProjectWriteRequest,
} from "./lib/constants";
import { modelHolding, releaseModel } from "./lib/control";
import { SandboxRepo } from "./lib/git";
import { approveButton } from "./lib/hook_checks";
import { clickChatInList, loginInBrowser, sendMessage, shot, switchToAuto } from "./lib/ui";

// 回合卡片（ADR-0341 PR 3）：沙盒裡用真的 git 建 repo；靈魂在這一回合改了專案裡的檔，
// 回覆下方列出來，點檔名看這一回合開始時的 commit 到現在的 diff；重新整理後還在（存在回覆上）。
const SOUL = "TurnCardSoul";
const PROJECT = "turn-card-project";
// 靈魂的專案根要在工作區裡（沙盒的 workspace）；git 畫面那個用管理員，可以放在外面
const FOLDER = "workspace/turn-card-project";
const TITLE = "回合卡片的對話";
const SEED_EPOCH_MS = 1_790_000_000_000;

test("回合卡片：靈魂改了專案裡的檔，回覆下方列出來、點檔名看這一回合的 diff、重新整理後還在", async ({ page }, info) => {
  const admin = await adminLogin();
  await createSoul(admin, SOUL);
  const repo = new SandboxRepo(FOLDER);
  try {
    repo.write("game.js", "let score = 0;\n");
    repo.write("notes.txt", "沒有改的檔\n");
    repo.git("init", "-q");
    repo.git("add", "game.js", "notes.txt");
    repo.git("commit", "-q", "-m", "第一版");
    await createProject(admin, PROJECT, "卡片專案", FOLDER);
    await createChat(admin, { id: "turn-card-chat", title: TITLE, agentId: SOUL, projectId: PROJECT, updatedAt: SEED_EPOCH_MS });
    await loginInBrowser(page);
    await clickChatInList(page, TITLE);

    await sendMessage(page, projectWriteRequest("game.js"));
    await approveButton(page).click();
    await expect(page.getByText(FAKE_AFTER_TOOL_REPLY).first()).toBeVisible();
    const card = page.getByRole("region", { name: "這一回合改的檔" });
    await expect(card).toContainText("這一回合改了 1 個檔");
    const row = card.getByRole("button", { name: "看 game.js 的 diff" });
    await expect(row).toContainText("+1 −1");
    await expect(card).not.toContainText("notes.txt");
    await shot(page, info, "card", card);

    await row.click();
    const dialog = page.getByRole("dialog");
    await expect(dialog.getByText("-let score = 0;")).toBeVisible();
    await expect(dialog.getByText("+let score = 1;")).toBeVisible();
    await shot(page, info, "diff", dialog);
    await page.keyboard.press("Escape");
    await expect(dialog).toHaveCount(0);

    // 卡片存在回覆上：重新整理後還在
    await page.reload();
    await clickChatInList(page, TITLE);
    await expect(page.getByRole("region", { name: "這一回合改的檔" })).toContainText("這一回合改了 1 個檔");

    // 什麼都沒改的回合不出卡片：等回合結束（停止鈕消失；卡片在結束前送）再數
    await sendMessage(page, "只是聊聊");
    await expect(page.getByText(FAKE_TEXT_REPLY).first()).toBeVisible();
    await expect(page.getByTitle("停止", { exact: true })).toHaveCount(0, { timeout: 30_000 });
    await expect(page.getByRole("region", { name: "這一回合改的檔" })).toHaveCount(1);
  } finally {
    repo.release();
  }
});

// 能改專案的子代理，派它的那一回合等它做完（sub-wait，ADR-0341 修訂）：它改的檔才在那一回合的卡片上。
// 這個靈魂有看板工具（mission_tools），不等的話會走背景、先回憑證，這一回合馬上結束。Auto：假審查員
// 放行派工；專案不在專用空間，走「能改專案」而不是能跑指令。
// 卡片列出子代理改的檔由 pytest 用真的 git 證明（test_subagent_project_access）：這個沙盒的工作區在
// Touka 自己的資料夾裡，子代理沒有靈魂那種權限，寫專案檔會被當成受保護的位置拒絕（正式環境的工作區
// 不在那裡）。
const SUB_SOUL = "TurnCardSubagentSoul";
const SUB_PROJECT = "turn-card-subagent-project";
const SUB_FOLDER = "workspace/turn-card-subagent-project";
const SUB_TITLE = "子代理改檔的對話";
// 子代理扣住時多看一下：不等的話主代理這段時間就拿到憑證、回覆、結束這一回合
const NOT_ENDED_WINDOW_MS = 2_000;

test.afterEach(async () => {
  await releaseModel();
});

test("回合卡片：子代理能改專案時，派它的那一回合等它做完才結束", async ({ page }, info) => {
  const admin = await adminLogin();
  await createSoul(admin, SUB_SOUL);
  const repo = new SandboxRepo(SUB_FOLDER);
  try {
    repo.write("game.js", "let score = 0;\n");
    await createProject(admin, SUB_PROJECT, "子代理卡片專案", SUB_FOLDER);
    await createChat(admin, { id: "turn-card-subagent-chat", title: SUB_TITLE, agentId: SUB_SOUL, projectId: SUB_PROJECT, updatedAt: SEED_EPOCH_MS });
    await loginInBrowser(page);
    await clickChatInList(page, SUB_TITLE);
    await switchToAuto(page);

    await sendMessage(page, subagentProjectWriteRequest("game.js"));
    await modelHolding();
    // 子代理扣在開頭：派工還沒回，主代理沒有回覆，這一回合還沒結束
    const subagent = page.getByRole("group", { name: "子代理" });
    await expect(subagent).toContainText("還在跑");
    await page.waitForTimeout(NOT_ENDED_WINDOW_MS);
    await expect(page.getByText(FAKE_AFTER_TOOL_REPLY)).toHaveCount(0);
    await expect(page.getByTitle("停止", { exact: true })).toHaveCount(1);

    await releaseModel();
    await expect(page.getByText(FAKE_AFTER_TOOL_REPLY).first()).toBeVisible();
    await expect(page.getByTitle("停止", { exact: true })).toHaveCount(0, { timeout: 30_000 });
    // 子代理卡片寫等它做完的派法：那一組工具做完後自己收起來，收起來再按開（不盲按）
    const toggle = page.getByTestId("tool-group-row").getByRole("button").first();
    await expect(toggle).toHaveAttribute("aria-expanded", "false");
    await toggle.click();
    await expect(toggle).toHaveAttribute("aria-expanded", "true");
    await expect(subagent).toContainText("等它做完");
    await expect(subagent).not.toContainText("背景執行");
    await shot(page, info, "subagent-waited", subagent);
  } finally {
    repo.release();
  }
});
