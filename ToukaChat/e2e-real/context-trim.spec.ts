import fs from "node:fs";
import path from "node:path";
import { expect, test } from "@playwright/test";
import { adminLogin, createChat, createProject, createSoul } from "./lib/api";
import { FAKE_AFTER_TOOL_REPLY, FAKE_MODEL_ID } from "./lib/constants";
import { modelCalls, removeSandboxConfig, resetRecorders, writeSandboxConfig } from "./lib/control";
import { SandboxRepo } from "./lib/git";
import { clickChatInList, loginInBrowser, sendMessage, shot } from "./lib/ui";

// 一輪內清掉較早的工具結果（ADR-0366）：上限設小，同一個大檔讀三次，每一步都把上一份換成
// 一句話，這一輪照樣做完；畫面只有一則提示、帶總數，重新整理後還是一則。假模型回報的用量是 1，
// 觸發靠估計量。

const FOLDER = "workspace/context-trim-project";
const PROJECT = "context-trim-project";
const CHAT = "清舊工具結果的對話";
const MARK = "E2E-BIG-FILE-MARK";
const CLEARED = "An earlier tool result was cleared to make room";
const SEED_EPOCH_MS = 1_790_000_000_000;
const WINDOWS = "model_context_windows.json";

test.beforeEach(() => {
  writeSandboxConfig(WINDOWS, { windows: { [FAKE_MODEL_ID.toLowerCase()]: 3000 } });
});

test.afterEach(() => {
  removeSandboxConfig(WINDOWS);
});

test("工具結果太多：較早的換成一句話，這一輪做完，提示留著", async ({ page }, info) => {
  const admin = await adminLogin();
  const repo = new SandboxRepo(FOLDER);
  // 約 12 KB（低於工具結果的截短上限 40,000 字），估計約 3,500 token，超過上限 3,000 的 75%
  fs.writeFileSync(path.join(repo.root, "big.txt"), `${MARK}\n${"x".repeat(12_000)}\n`);
  await createProject(admin, PROJECT, "清理專案", FOLDER);
  await createSoul(admin, "TrimSoul", ["read"], FAKE_MODEL_ID);
  await createChat(admin, { id: "context-trim-chat", title: CHAT, agentId: "TrimSoul", projectId: PROJECT, updatedAt: SEED_EPOCH_MS });
  await loginInBrowser(page);
  await resetRecorders();
  await clickChatInList(page, CHAT);

  await sendMessage(page, "E2E_SEQ_FILL_CONTEXT:go 請把這個檔讀三次");
  await expect(page.getByText(FAKE_AFTER_TOOL_REPLY).first()).toBeVisible();
  await expect(page.getByTitle("停止", { exact: true })).toHaveCount(0, { timeout: 30_000 });
  const trimmed = page.getByTestId("turn-warning-list").getByText(/已清掉較早的/);
  await expect(trimmed).toHaveCount(1); // 清了兩次，提示只有一則
  await expect(trimmed).toHaveText(/已清掉較早的 2 個工具結果/);

  const [, second, third, fourth] = (await modelCalls()).filter((call) => !call.reviewer).map((call) => call.allText);
  expect(second.split(MARK)).toHaveLength(2);
  expect(third).toContain(CLEARED);
  expect(third.split(MARK)).toHaveLength(2); // 不清的話會出現兩次
  expect(fourth.split(CLEARED)).toHaveLength(3); // 較早的兩份都換掉了
  expect(fourth.split(MARK)).toHaveLength(2);
  await shot(page, info, "trimmed");

  await page.reload();
  await clickChatInList(page, CHAT);
  await expect(trimmed).toHaveCount(1);
  await expect(trimmed).toHaveText(/已清掉較早的 2 個工具結果/);
  await shot(page, info, "after-reload");
});
