import fs from "node:fs";
import path from "node:path";
import { expect, test } from "@playwright/test";
import { adminLogin, createChat, createProject, createSoul } from "./lib/api";
import { FAKE_AFTER_TOOL_REPLY, projectReadRequest } from "./lib/constants";
import { modelCalls, resetRecorders } from "./lib/control";
import { SandboxRepo } from "./lib/git";
import { clickChatInList, loginInBrowser, sendMessage, shot } from "./lib/ui";

// 專案自己的 AGENTS.md 自動帶給靈魂（ADR-0363 PR 4）：根目錄那份第一次請求就有；子資料夾那份，
// 等靈魂讀了那個資料夾裡的檔才接在工具結果後面。

const FOLDER = "workspace/project-rules-project";
const PROJECT = "project-rules-project";
const CHAT = "專案規則的對話";
const SEED_EPOCH_MS = 1_790_000_000_000;

test("專案的 AGENTS.md：根目錄的一開始就有，子資料夾的讀到才有", async ({ page }, info) => {
  const admin = await adminLogin();
  const repo = new SandboxRepo(FOLDER);
  fs.mkdirSync(path.join(repo.root, "game"), { recursive: true });
  fs.writeFileSync(path.join(repo.root, "AGENTS.md"), "E2E-ROOT-RULE\n");
  fs.writeFileSync(path.join(repo.root, "game", "AGENTS.md"), "E2E-FOLDER-RULE\n");
  fs.writeFileSync(path.join(repo.root, "game", "a.txt"), "hello\n");
  await createProject(admin, PROJECT, "規則專案", FOLDER);
  await createSoul(admin, "RulesSoul", ["read"]);
  await createChat(admin, { id: "project-rules-chat", title: CHAT, agentId: "RulesSoul", projectId: PROJECT, updatedAt: SEED_EPOCH_MS });
  await loginInBrowser(page);
  await resetRecorders();
  await clickChatInList(page, CHAT);

  await sendMessage(page, projectReadRequest("game/a.txt"));
  await expect(page.getByText(FAKE_AFTER_TOOL_REPLY).first()).toBeVisible();

  const [first, second] = (await modelCalls()).filter((call) => !call.reviewer).map((call) => call.allText);
  expect(first).toContain("E2E-ROOT-RULE");
  expect(first).not.toContain("E2E-FOLDER-RULE");
  expect(second).toContain("E2E-FOLDER-RULE");
  expect(second.match(/E2E-ROOT-RULE/g)).toHaveLength(1);
  await shot(page, info, "answered");
});
