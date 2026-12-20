import fs from "node:fs";
import path from "node:path";
import { expect, test } from "@playwright/test";
import { adminLogin, createChat, createProject, createSoul, savedMessages } from "./lib/api";
import { FAKE_TEXT_REPLY } from "./lib/constants";
import { modelCalls, resetRecorders } from "./lib/control";
import { SandboxRepo } from "./lib/git";
import { clickChatInList, composer, loginInBrowser, shot } from "./lib/ui";

// 輸入框的 @檔案（ADR-0363 PR 6）：清單列得出專案的檔，送出時內容接在原文後面；畫面上的訊息還是原文。

const FOLDER = "workspace/mention-file-project";
const PROJECT = "mention-file-project";
const CHAT = "附檔案的對話";
const SEED_EPOCH_MS = 1_790_000_000_000;

test("@檔案：從清單選一個檔，模型收到內容", async ({ page }, info) => {
  const admin = await adminLogin();
  const repo = new SandboxRepo(FOLDER);
  fs.mkdirSync(path.join(repo.root, "docs"), { recursive: true });
  fs.writeFileSync(path.join(repo.root, "docs", "todo.md"), "E2E-FILE-WORDS\n");
  await createProject(admin, PROJECT, "附檔專案", FOLDER);
  await createSoul(admin, "MentionSoul", []);
  await createChat(admin, { id: "mention-file-chat", title: CHAT, agentId: "MentionSoul", projectId: PROJECT, updatedAt: SEED_EPOCH_MS });
  await loginInBrowser(page);
  await resetRecorders();
  await clickChatInList(page, CHAT);

  await composer(page).pressSequentially("照這個做 @todo");
  await expect(page.getByText("docs/todo.md")).toBeVisible();
  await shot(page, info, "list");
  await page.getByText("docs/todo.md").click(); // 點得到才算：以前整個清單被輸入框的外框切掉
  await expect(composer(page)).toHaveValue("照這個做 @docs/todo.md ");
  await shot(page, info, "picked");
  await composer(page).press("Enter");
  await expect(page.getByText(FAKE_TEXT_REPLY).first()).toBeVisible();

  const [call] = (await modelCalls()).filter((one) => !one.reviewer);
  expect(call.lastText).toContain("照這個做 @docs/todo.md");
  expect(call.lastText.indexOf("[Attached file: docs/todo.md]")).toBeGreaterThan(call.lastText.indexOf("照這個做"));
  expect(call.lastText).toContain("E2E-FILE-WORDS");
  await expect(page.getByText("E2E-FILE-WORDS")).toHaveCount(0);
  await shot(page, info, "answered");

  // 存檔只有你寫的字、不存檔案內容；後端看得出這則提到檔，不全是你的話
  const [said] = (await savedMessages(admin, "mention-file-chat")).filter((one) => one.role === "user");
  expect(said).toMatchObject({ content: "照這個做 @docs/todo.md " });
});
