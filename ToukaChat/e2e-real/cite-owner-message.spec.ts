import { expect, test } from "@playwright/test";
import { adminLogin, createChat, createProject, createSoul, disableHooks, savedSnapshot } from "./lib/api";
import {
  CITED_WORDS,
  FAKE_AFTER_TOOL_REPLY,
  FAKE_TEXT_REPLY,
  REVIEWER_GRANT_SCOPE,
  STANDING_WORDS,
  SUBAGENT_GOAL,
} from "./lib/constants";
import { modelCalls, moveToProjectSpace, resetRecorders } from "./lib/control";
import { approveButton } from "./lib/hook_checks";
import { clickChatInList, loginInBrowser, sendMessage, shot, switchToAuto } from "./lib/ui";

// ADR-0357 PR-B2b：你在輸入框說過「以後都不用問」，之後靈魂請審查員看那句；審查員看到的是伺服器存的
// 完整原文，記成授權之後聊天裡有提示、專案側欄看得到。專案在專用空間才有新標準。
const SOUL = "CiteSoul";
const PROJECT = "cite-project";
const CHAT = "cite-chat";
const TOOL = "cite_owner_message";

test("說過以後不用問，之後靈魂引用那句、審查員記下", async ({ page }, info) => {
  const admin = await adminLogin();
  await disableHooks(admin);
  // 只勾執行指令：引用的工具跟著它一起開
  await createSoul(admin, SOUL, ["execute_command", "dispatch_subagent"]);
  await createProject(admin, PROJECT, "引用專案", PROJECT);
  moveToProjectSpace(PROJECT);
  await createChat(admin, { id: CHAT, title: "引用的對話", agentId: SOUL, projectId: PROJECT });
  await resetRecorders();
  await loginInBrowser(page);
  await clickChatInList(page, "引用的對話");

  await sendMessage(page, STANDING_WORDS);
  await expect(page.getByText(FAKE_TEXT_REPLY)).toHaveCount(1);
  const manual = (await modelCalls()).filter((call) => call.turnText.includes(STANDING_WORDS));
  expect(manual.length).toBeGreaterThan(0);
  expect(manual.every((call) => !call.tools.includes(TOOL))).toBe(true); // Manual 沒有審查員會看，不列

  await switchToAuto(page);
  await expect.poll(async () => (await savedSnapshot(admin, CHAT)).session.auth_level).toBe("Auto");
  await sendMessage(page, "E2E_SEQ_CITE:go 照剛剛說的做");
  await expect(page.getByText(FAKE_AFTER_TOOL_REPLY)).toHaveCount(1);
  await expect(approveButton(page)).toHaveCount(0);

  const calls = await modelCalls();
  const own = calls.filter((call) => !call.reviewer && call.tools.includes("dispatch_subagent") && call.turnText.includes("E2E_SEQ_CITE"));
  expect(own.length).toBeGreaterThan(0);
  expect(own.every((call) => call.tools.includes(TOOL))).toBe(true);
  const subagent = calls.filter((call) => !call.reviewer && call.turnText.includes(SUBAGENT_GOAL));
  expect(subagent.length).toBeGreaterThan(0);
  expect(subagent.every((call) => !call.tools.includes(TOOL))).toBe(true);
  const [review, ...more] = calls.filter((call) => call.reviewer);
  expect(more).toEqual([]); // 引用本身不送審
  expect(review.allText).toContain(`{"id": "cited_1", "message": "${STANDING_WORDS}"`);
  expect(STANDING_WORDS).not.toBe(CITED_WORDS); // 靈魂只抄一段，審查員看到整則
  // 原意也是伺服器存下的那份：第一則與這一輪這則都是原文
  expect(review.allText).toContain(`"first": "${STANDING_WORDS}"`);
  expect(review.allText).toContain('"latest": "E2E_SEQ_CITE:go 照剛剛說的做"');

  const notices = page.getByTestId("turn-notice-list");
  await expect(notices).toContainText(`審查員記下了以後不用再問的事：${REVIEWER_GRANT_SCOPE}`);
  await shot(page, info, "noted", notices);
  await page.getByRole("button", { name: "工具面板" }).click();
  await page.getByRole("button", { name: "PROJECT" }).click();
  const panel = page.getByRole("region", { name: "不用再問的事" });
  await expect(panel.getByRole("listitem")).toHaveCount(1);
  await expect(panel.getByRole("listitem")).toContainText(STANDING_WORDS);
  await shot(page, info, "listed", panel);
});
