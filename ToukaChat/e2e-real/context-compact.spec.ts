import fs from "node:fs";
import path from "node:path";
import { expect, test } from "@playwright/test";
import { adminLogin, createChat, createProject, createSoul } from "./lib/api";
import { FAKE_AFTER_TOOL_REPLY, FAKE_COMPACT_SUMMARY, FAKE_MODEL_ID } from "./lib/constants";
import { modelCalls, removeSandboxConfig, resetRecorders, writeSandboxConfig } from "./lib/control";
import { SandboxRepo } from "./lib/git";
import { clickChatInList, loginInBrowser, sendMessage, shot } from "./lib/ui";

// 一輪內摘要整理（ADR-0369）：上限設小，先讀 4 個小檔（太短、清不掉），再讀一個大檔，清完還太滿，
// 較早的內容（含之前很長的一段對話）換成摘要＋使用者原話，這一輪照樣做完，畫面出現分隔線，
// 重新整理後還在。假模型回報的用量是 1，觸發靠估計量；被換掉那段要夠大才叫摘要員，所以先放一段長對話。

const FOLDER = "workspace/context-compact-project";
const PROJECT = "context-compact-project";
const CHAT = "一輪內整理的對話";
const EARLIER_WORDS = "E2E-EARLIER-WORDS 之前說過：別動 README";
const LONG_ANSWER = "較".repeat(9_000); // 約 9,000 token：被換掉那段夠大
const REQUEST = "E2E_SEQ_SMALL_READS:go 請把這些檔讀一遍";
const SEED_EPOCH_MS = 1_790_000_000_000;
const WINDOWS = "model_context_windows.json";
const DIVIDER = "較早的內容已整理";

test.beforeEach(() => {
  writeSandboxConfig(WINDOWS, { windows: { [FAKE_MODEL_ID.toLowerCase()]: 4000 } });
});

test.afterEach(() => {
  removeSandboxConfig(WINDOWS);
});

const node = (id: string, parentId: string | null, childrenIds: string[], rest: object) =>
  ({ id, parentId, childrenIds, ...rest });

test("清完還太滿：較早的換成摘要和原話，這一輪做完，分隔線留著", async ({ page }, info) => {
  const admin = await adminLogin();
  const repo = new SandboxRepo(FOLDER);
  for (const n of [1, 2, 3, 4]) fs.writeFileSync(path.join(repo.root, `small${n}.txt`), `E2E-SMALL-${n}\n${"s".repeat(600)}\n`);
  // 約 12 KB，估計約 3,500 token，單獨就超過上限 4,000 的 75%
  fs.writeFileSync(path.join(repo.root, "big.txt"), `E2E-BIG\n${"x".repeat(12_000)}\n`);
  await createProject(admin, PROJECT, "整理專案", FOLDER);
  await createSoul(admin, "CompactSoul", ["read"], FAKE_MODEL_ID);
  await createChat(admin, {
    id: "context-compact-chat", title: CHAT, agentId: "CompactSoul", projectId: PROJECT, updatedAt: SEED_EPOCH_MS,
    messages: {
      currentId: "a1",
      messages: {
        u1: node("u1", null, ["a1"], { role: "user", content: EARLIER_WORDS }),
        a1: node("a1", "u1", [], { role: "assistant", content: LONG_ANSWER }),
      },
    },
  });
  await loginInBrowser(page);
  await resetRecorders();
  await clickChatInList(page, CHAT);

  await sendMessage(page, REQUEST);
  await expect(page.getByText(FAKE_AFTER_TOOL_REPLY).first()).toBeVisible({ timeout: 60_000 });
  await expect(page.getByTitle("停止", { exact: true })).toHaveCount(0, { timeout: 30_000 });
  await expect(page.getByTestId("turn-compaction-divider").first()).toContainText(DIVIDER);

  const calls = await modelCalls();
  expect(calls.filter((call) => call.compactor)).toHaveLength(1);
  const chat = calls.filter((call) => !call.reviewer && !call.compactor);
  const after = chat.at(-1)?.allText ?? "";
  expect(after).toContain(FAKE_COMPACT_SUMMARY);
  expect(after).toContain(REQUEST); // 這一輪那則原文
  expect(after).toContain("E2E-EARLIER-WORDS"); // 較早的人話原文
  expect(after).not.toContain(LONG_ANSWER); // 較早的長回答換掉了
  expect(after).not.toContain("E2E-SMALL-1");
  expect(after).toContain("E2E-SMALL-3"); // 最近 3 步原樣
  expect(after).toContain("E2E-BIG");
  await shot(page, info, "compacted");

  await page.reload();
  await clickChatInList(page, CHAT);
  await expect(page.getByTestId("turn-compaction-divider").first()).toContainText(DIVIDER);
  await shot(page, info, "after-reload");
});
