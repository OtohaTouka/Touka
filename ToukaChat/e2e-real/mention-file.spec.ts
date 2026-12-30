import fs from "node:fs";
import path from "node:path";
import { expect, test } from "@playwright/test";
import { adminLogin, createChat, createProject, createSoul, deleteProject, savedMessages } from "./lib/api";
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

test("整個工作區登記成專案：其他專案的檔案不列、提不到，清單說為什麼", async ({ page }, info) => {
  const admin = await adminLogin();
  const id = "whole-workspace";
  const title = "整個工作區的對話";
  const mine = new SandboxRepo("workspace/workspace-notes");
  mine.write("next-door-plan.md", "E2E-WORKSPACE-WORDS\n");
  const nextDoor = new SandboxRepo("workspace/touka-projects/next-door"); // 別的專案的資料夾
  nextDoor.write("next-door-secret.md", "E2E-OTHER-PROJECT-WORDS\n");
  await createProject(admin, id, "整個工作區", "workspace");
  try {
    await createSoul(admin, "WorkspaceSoul", []);
    await createChat(admin, { id: "whole-workspace-chat", title, agentId: "WorkspaceSoul", projectId: id, updatedAt: SEED_EPOCH_MS });
    await loginInBrowser(page);
    await resetRecorders();
    await clickChatInList(page, title);

    await composer(page).pressSequentially("看 @next-door");
    await expect(page.getByText("workspace-notes/next-door-plan.md")).toBeVisible();
    await expect(page.getByText(/next-door-secret/)).toHaveCount(0);
    await shot(page, info, "workspace-list");
    await composer(page).fill("看 @touka-projects/next-door/next-door-secret.md 和 @workspace-notes/next-door-plan.md ");
    await composer(page).press("Enter");
    await expect(page.getByText(FAKE_TEXT_REPLY).first()).toBeVisible();
    const [call] = (await modelCalls()).filter((one) => !one.reviewer);
    expect(call.lastText).toContain("E2E-WORKSPACE-WORDS");
    expect(call.allText).not.toContain("E2E-OTHER-PROJECT-WORDS");

    await page.getByRole("button", { name: "工具面板" }).click();
    await page.getByRole("button", { name: "PROJECT" }).click();
    const note = page.getByText("裡面是其他專案的資料夾，這裡不列");
    await note.scrollIntoViewIfNeeded();
    await expect(note).toHaveCount(1);
    await page.getByRole("button", { name: "touka-projects", exact: true }).click(); // 展開也是空的
    await expect(page.getByRole("button", { name: "next-door", exact: true })).toHaveCount(0);
    await shot(page, info, "workspace-tree");
  } finally {
    await deleteProject(admin, id);
  }
});
