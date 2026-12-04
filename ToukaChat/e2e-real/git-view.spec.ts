import { expect, test } from "@playwright/test";
import { adminLogin, createChat, createProject, createSoul } from "./lib/api";
import { SandboxRepo } from "./lib/git";
import { clickChatInList, loginInBrowser, sendMessage, shot } from "./lib/ui";

// 專案的 git 畫面（ADR-0341 PR 2）：沙盒裡用真的 git 建 repo，畫面經真的後端讀（後端不跑 git）。
const SOUL = "GitViewSoul";
const PROJECT = "git-view-project";
const FOLDER = "git-view-project";
const TITLE = "看 git 的對話";
const SEED_EPOCH_MS = 1_790_000_000_000;

test("專案的 git：頂列寫分支、側欄列 commit 與改動、點檔名看 diff、回合結束自己更新", async ({ page }, info) => {
  const admin = await adminLogin();
  await createSoul(admin, SOUL);
  const repo = new SandboxRepo(FOLDER);
  try {
    repo.write("game.js", "let score = 0;\nlet lives = 3;\n");
    // 路徑很長的檔（標題折成好幾行）：每一行都改，diff 很長
    const deep = `${"a".repeat(50)}/${"b".repeat(50)}/${"c".repeat(50)}/evil.js`;
    const wave = (n: number) => Array.from({ length: 40 }, (_, i) => `let d${i} = ${i + n};\n`).join("");
    repo.write(deep, wave(0));
    repo.git("init", "-q");
    repo.git("add", "game.js", deep);
    repo.git("commit", "-q", "-m", "第一版\u202Eexe.js");
    repo.git("switch", "-q", "-c", "feature");
    // 最後一行很長（中間墊一長串空白）：對話框要能橫向捲到行尾，看得到後面的字
    // 中間多 40 行：diff 夠長，畫面很矮時對話框才會撐出畫面（下面量）
    const filler = Array.from({ length: 40 }, (_, i) => `let wave${i} = ${i};\n`).join("");
    repo.write("game.js", `let score = 0;\nlet lives = 5;\n${filler}let level = 1;${" ".repeat(300)}// TAIL-MARK\n`);
    repo.write(deep, wave(1));
    repo.write(".env", "TOKEN=secret-should-not-show\n");
    // 一般帳號的專案根要在工作區裡；這裡用管理員，專案放沙盒
    await createProject(admin, PROJECT, "方塊專案", FOLDER);
    await createChat(admin, { id: "git-view-chat", title: TITLE, agentId: SOUL, projectId: PROJECT, updatedAt: SEED_EPOCH_MS });
    await loginInBrowser(page);
    await clickChatInList(page, TITLE);

    const chip = page.getByRole("status", { name: "專案 方塊專案，分支 feature" });
    await expect(chip).toBeVisible();
    await shot(page, info, "chip", chip);

    await page.getByRole("button", { name: "工具面板" }).click();
    await page.getByRole("button", { name: "PROJECT" }).click();
    const panel = page.getByRole("region", { name: "Git" });
    await expect(panel.getByText("分支 feature")).toBeVisible();
    // commit 訊息裡改變文字方向的字顯示成跳脫碼
    await expect(panel.getByText("第一版\\u202eexe.js")).toBeVisible();
    await expect(panel.getByText("已修改 (2)")).toBeVisible();
    await expect(panel.getByText("新檔 (1)")).toBeVisible();
    await shot(page, info, "panel", panel);

    await panel.getByRole("button", { name: "看 game.js 的 diff" }).click();
    const dialog = page.getByRole("dialog");
    await expect(dialog.getByText("-let lives = 3;")).toBeVisible();
    await expect(dialog.getByText("+let lives = 5;")).toBeVisible();
    await expect(dialog.getByText("+let level = 1;")).toBeVisible();
    const tail = await dialog.getByText(/TAIL-MARK/).evaluate((line) => {
      const pre = line.closest("pre");
      return { line: line.scrollWidth - line.clientWidth, pre: pre ? pre.scrollWidth - pre.clientWidth : 0 };
    });
    expect(tail.line).toBeLessThanOrEqual(1); // 那一行沒有被裁掉
    expect(tail.pre).toBeGreaterThan(0); // 對話框可以橫向捲
    await shot(page, info, "diff", dialog);
    // 畫面很矮（橫放的手機）：對話框不超出畫面，捲得到最後一行
    const size = page.viewportSize();
    await page.setViewportSize({ width: 812, height: 375 });
    const box = await dialog.boundingBox();
    expect(box !== null && box.y >= 0 && box.y + box.height <= 375).toBe(true);
    const lastLine = dialog.getByText(/TAIL-MARK/);
    await lastLine.scrollIntoViewIfNeeded();
    await expect(lastLine).toBeInViewport();
    await page.keyboard.press("Escape");
    // 路徑很長：標題不被壓扁（整個看得到），diff 區也不被壓到只剩一兩行，對話框自己捲。
    // 先回到原本的大小再點：畫面很矮時側欄的按鈕在畫面外，CI 上還有隔離警告列蓋住
    if (size) await page.setViewportSize(size);
    await panel.getByRole("button", { name: `看 ${deep} 的 diff` }).click();
    await expect(dialog.getByText("+let d39 = 40;")).toBeAttached();
    await page.setViewportSize({ width: 812, height: 375 });
    const squeeze = await dialog.evaluate((el) => {
      const title = el.querySelector("h2");
      const pre = el.querySelector("pre");
      return {
        title: title ? title.scrollHeight - title.clientHeight : -1,
        pre: pre ? pre.clientHeight : 0,
      };
    });
    expect(squeeze.title).toBeLessThanOrEqual(1);
    expect(squeeze.pre).toBeGreaterThanOrEqual(120);
    if (size) await page.setViewportSize(size);
    await page.keyboard.press("Escape");
    await expect(dialog).toHaveCount(0);

    // .env 類的檔不顯示內容
    await panel.getByRole("button", { name: "看 .env 的 diff" }).click();
    await expect(dialog.getByText("這個檔可能有密碼或金鑰，不顯示內容")).toBeVisible();
    await expect(dialog.getByText(/secret-should-not-show/)).toHaveCount(0);
    await page.keyboard.press("Escape");

    // 第二則：回合結束後側欄自己重讀（不按重新整理）
    repo.write("level.js", "export const LEVELS = 10;\n");
    await sendMessage(page, "再看一次 git");
    await expect(panel.getByText("新檔 (2)")).toBeVisible();
    await shot(page, info, "after-turn", panel);
  } finally {
    repo.release();
  }
});
