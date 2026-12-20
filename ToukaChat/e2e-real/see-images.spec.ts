import fs from "node:fs";
import path from "node:path";
import { expect, test, type Page } from "@playwright/test";
import { adminLogin, createChat, createProject, createSoul } from "./lib/api";
import { FAKE_AFTER_TOOL_REPLY, FAKE_MODEL_ID, FAKE_TEXT_REPLY, FAKE_VISION_MODEL_ID, projectReadRequest } from "./lib/constants";
import { modelCalls, resetRecorders } from "./lib/control";
import { SandboxRepo } from "./lib/git";
import { clickChatInList, loginInBrowser, sendMessage, shot } from "./lib/ui";

// 靈魂用 read 讀專案裡的圖（ADR-0363 PR 3a）：看得到圖的模型，下一次請求裡就有那張圖；
// 看不到圖的只拿到一句話。畫面上都不會出現圖的內容（base64）。

const RED_1X1 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4z8AAAAMBAQDJ/pLvAAAAAElFTkSuQmCC";
const FOLDER = "workspace/see-images-project";
const PROJECT = "see-images-project";
const SEEING = "看得到圖的對話";
const BLIND = "看不到圖的對話";
const SEED_EPOCH_MS = 1_790_000_000_000;

/** 在這段對話請靈魂讀圖，回模型最後一次收到的全部文字。 */
async function askToRead(page: Page, title: string, reply: string): Promise<string> {
  await resetRecorders();
  await clickChatInList(page, title);
  await sendMessage(page, projectReadRequest("shot.png"));
  await expect(page.getByText(reply).first()).toBeVisible();
  await expect(page.getByTitle("停止", { exact: true })).toHaveCount(0, { timeout: 30_000 });
  await expect(page.locator("body")).not.toContainText(RED_1X1);
  return (await modelCalls()).filter((call) => !call.reviewer).at(-1)?.allText ?? "";
}

test("讀專案裡的圖：看得到圖的模型收到圖，看不到的收到一句話", async ({ page }, info) => {
  const admin = await adminLogin();
  const repo = new SandboxRepo(FOLDER);
  fs.writeFileSync(path.join(repo.root, "shot.png"), Buffer.from(RED_1X1, "base64"));
  await createProject(admin, PROJECT, "看圖專案", FOLDER);
  for (const [agentId, title, model] of [["SeeingSoul", SEEING, FAKE_VISION_MODEL_ID], ["BlindSoul", BLIND, FAKE_MODEL_ID]]) {
    await createSoul(admin, agentId, ["read"], model);
    await createChat(admin, { id: `see-images-${agentId}`, title, agentId, projectId: PROJECT, updatedAt: SEED_EPOCH_MS });
  }
  await loginInBrowser(page);

  // 圖在工具結果後面的一則 user 訊息裡，所以假模型當成使用者說話來回
  expect(await askToRead(page, SEEING, FAKE_TEXT_REPLY)).toContain(`data:image/png;base64,${RED_1X1}`);
  await shot(page, info, "seeing");

  const blind = await askToRead(page, BLIND, FAKE_AFTER_TOOL_REPLY);
  expect(blind).toContain("not known to accept images");
  expect(blind).not.toContain(RED_1X1);
  await shot(page, info, "blind");
});
