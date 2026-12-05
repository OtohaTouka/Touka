import { expect, test } from "@playwright/test";
import { adminLogin, createChat, createProject, createSoul } from "./lib/api";
import { FAKE_AFTER_TOOL_REPLY, FAKE_TEXT_REPLY, projectWriteRequest } from "./lib/constants";
import { SandboxRepo } from "./lib/git";
import { approveButton } from "./lib/hook_checks";
import { clickChatInList, loginInBrowser, sendMessage, shot } from "./lib/ui";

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
