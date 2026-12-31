import fs from "node:fs";
import path from "node:path";
import { expect, test } from "@playwright/test";
import { adminLogin, createChat, createProject, createSoul, savedMessages } from "./lib/api";
import { FAKE_AFTER_TOOL_REPLY } from "./lib/constants";
import { refuseTurnRecords, turnRecords } from "./lib/control";
import { SandboxRepo } from "./lib/git";
import { clickChatInList, composer, loginInBrowser, reloadAndSettle, sendMessage, shot } from "./lib/ui";

// 完整紀錄（ADR-0382）：工具印出的全文與 @檔案 的內容，存在那一則底下；存不成時聊天照常，並且說出來。

const FOLDER = "workspace/turn-records-project";
const PROJECT = "turn-records-project";
const CHAT = "有完整紀錄的對話";
const CHAT_ID = "turn-records-chat";
const NOT_KEPT = "這一輪的完整工具紀錄可能沒有存齊，之後可能查不到全部內容。";
const SEED_EPOCH_MS = 1_790_000_000_000;
// 後端存在對話裡的一步最多 2,000 字（網頁開著時，畫面結束後會補存自己收到的整份）；中間這個記號只有全文才有
const FILE_TEXT = `${"頭".repeat(3_000)}E2E-MIDDLE-MARK${"尾".repeat(3_000)}`;

test.afterEach(() => {
  refuseTurnRecords(false);
});

test("完整紀錄：存在那一則底下；存不成時聊天照常、說出來", async ({ page }, info) => {
  const admin = await adminLogin();
  const repo = new SandboxRepo(FOLDER);
  fs.writeFileSync(path.join(repo.root, "big.txt"), `${FILE_TEXT}\n`);
  fs.mkdirSync(path.join(repo.root, "docs"), { recursive: true });
  fs.writeFileSync(path.join(repo.root, "docs", "todo.md"), "E2E-MENTIONED-WORDS\n");
  await createProject(admin, PROJECT, "紀錄專案", FOLDER);
  await createSoul(admin, "RecordsSoul", ["read"]);
  await createChat(admin, { id: CHAT_ID, title: CHAT, agentId: "RecordsSoul", projectId: PROJECT, updatedAt: SEED_EPOCH_MS });
  await loginInBrowser(page);
  await clickChatInList(page, CHAT);

  await composer(page).pressSequentially("E2E_SEQ_FILL_CONTEXT:go 照這個做 @todo");
  await page.getByText("docs/todo.md").click();
  await composer(page).press("Enter");
  await expect(page.getByText(FAKE_AFTER_TOOL_REPLY)).toHaveCount(1);
  await expect(page.getByTitle("停止", { exact: true })).toHaveCount(0); // 這一輪結束，後端已經寫完
  await expect(page.getByText(NOT_KEPT)).toHaveCount(0);

  const messages = await savedMessages(admin, CHAT_ID);
  const [said, reply] = ["user", "assistant"].map((role) => messages.find((one) => one.role === role));
  const kept = turnRecords(CHAT_ID);
  expect(kept.filter((one) => one.kind === "file")).toEqual([
    expect.objectContaining({ nodeId: said?.id, text: expect.stringContaining("E2E-MENTIONED-WORDS") }),
  ]);
  const steps = kept.filter((one) => one.kind === "step");
  expect(steps.map((one) => one.nodeId)).toEqual(Array(3).fill(reply?.id));
  expect(steps.every((one) => one.text.includes("E2E-MIDDLE-MARK"))).toBe(true);

  refuseTurnRecords(true);
  await sendMessage(page, "E2E_SEQ_FILL_CONTEXT:go 再做一次");
  const notice = page.getByText(NOT_KEPT);
  await expect(notice).toHaveCount(1); // 捲出去的訊息不在頁面上，所以兩則回覆用存檔數
  await expect(page.getByTitle("停止", { exact: true })).toHaveCount(0);
  const replies = (await savedMessages(admin, CHAT_ID)).filter((one) => one.role === "assistant");
  expect(replies.map((one) => String(one.content).includes(FAKE_AFTER_TOOL_REPLY))).toEqual([true, true]);
  await shot(page, info, "not-kept", notice);
  await reloadAndSettle(page);
  await clickChatInList(page, CHAT);
  await expect(notice).toHaveCount(1); // 重新整理後還在
  await shot(page, info, "reloaded", notice);
  expect(turnRecords(CHAT_ID)).toHaveLength(kept.length);
});
