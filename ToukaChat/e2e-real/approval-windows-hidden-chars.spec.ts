import { expect, test, type Locator, type Page } from "@playwright/test";
import { PASSWORD, seedChats } from "./lib/activity";
import {
  adminLogin,
  createSoul,
  createUser,
  disableHooks,
  latestSessionId,
  login,
  rejectTerminalApproval,
  savedSnapshot,
  sessionActivity,
  SOUL_TOOLS,
  stopChat,
  terminalHistory,
} from "./lib/api";
import {
  FAKE_TEXT_REPLY,
  MARKET_COMMAND_ON_WINDOW,
  MARKET_FILENAME,
  MARKET_HIDDEN_CODES,
  MARKET_NAME_ON_WINDOW,
  MARKET_SKILL_SHOWN,
  MARKET_SKILL_UNSHOWABLE,
  REVIEW_ESCALATE_REQUEST,
  REVIEWER_ESCALATE_CODES,
  REVIEWER_ESCALATE_REASON_ON_CARD,
  SKILL_MARKET,
  skillInstallRequest,
  subagentRequest,
} from "./lib/constants";
import { modelCalls, removeSandboxConfig, resetRecorders, writeSandboxConfig } from "./lib/control";
import { afterToolReply, approveButton, lastToolResultForModel } from "./lib/hook_checks";
import {
  clickChatInList,
  loginInBrowser,
  newChatWith,
  openChat,
  sendMessage,
  shot,
  switchToAuto,
} from "./lib/ui";

// 其他核准畫面也照實畫看不見的字（approval-windows-text，ADR-0347；ADR-0295 實際驗證）。
// 一、Auto 審查員轉給人，理由夾著零寬空格與右到左覆寫：卡上的理由是記號，整頁沒有原本的字；重新整理後照樣。
// 二、技能安裝視窗（模型申請安裝技能市場裡的技能）：名稱、參數裡的看不見的字變記號，參數裡的空白也畫出來。
//     絕不按核准（會寫設定並啟動 npx）；收尾用 API 拒絕，「下次再說」只關視窗、後端會一直等。
// 三、市場項目的參數夾著換頁字元：視窗畫不出來，不跳視窗、不安裝，模型收到「畫不出來」的拒絕。
// 四、靈魂的主人裡有一般帳號（ADR-0377 決定 14）：不列這個工具，一開始就聽到要找管理員（ADR-0316）；不跳視窗、不安裝。
// 演化部署是同一個視窗元件，但要真的建環境和試跑才叫得出來；那個視窗和「要安裝的 Python 套件」那一段
// 在 evolution-deploy-window.spec.ts 測，那裡沒有隱藏字元：部署視窗的隱藏字元只有單元測試。

async function expectNoRawCharacters(area: Locator, codes: number[]): Promise<void> {
  const text = await area.innerText();
  for (const code of codes) expect(text, `U+${code.toString(16)}`).not.toContain(String.fromCodePoint(code));
}

async function expectMarkedReason(page: Page): Promise<void> {
  await expect(approveButton(page)).toBeVisible({ timeout: 30_000 });
  await expect(page.getByText(REVIEWER_ESCALATE_REASON_ON_CARD, { exact: false })).toBeVisible();
  await expectNoRawCharacters(page.locator("body"), REVIEWER_ESCALATE_CODES);
}

test("審查員轉人的理由：看不見的字畫成記號，重新整理後照樣，按拒絕收掉", async ({ page }, info) => {
  const adminToken = await adminLogin();
  // hook 要人確認時執行器跳過審查員，先關掉 hooks
  await disableHooks(adminToken);
  await resetRecorders();
  await loginInBrowser(page);
  await openChat(page);
  await newChatWith(page);
  await switchToAuto(page);
  // 模式存進存檔後才送：執行時看的是存檔裡的模式
  await expect
    .poll(async () => (await savedSnapshot(adminToken, await latestSessionId(adminToken))).session.auth_level)
    .toBe("Auto");
  const sessionId = await latestSessionId(adminToken);
  try {
    await sendMessage(page, `${subagentRequest()} ${REVIEW_ESCALATE_REQUEST}`);
    await expectMarkedReason(page);
    await shot(page, info, "reason-marked");

    // 卡片還在等核准、串流開著，網路不會閒置：重新整理後直接等卡片
    await page.reload();
    await expectMarkedReason(page);

    await page.getByRole("button", { name: "拒絕", exact: true }).click();
    await expect(approveButton(page)).toHaveCount(0);
  } finally {
    await Promise.allSettled([stopChat(adminToken, sessionId)]);
  }
  await expect.poll(async () => (await sessionActivity(adminToken)).streams).toEqual([]);
});

/**
 * 有 request_skill_install 工具的靈魂與帳號（Manual：自帶視窗直接跳出來，不先跳一般卡）。
 * 靈魂的主人是建立它的管理員和這個帳號：這個帳號也是管理員時才裝得了（ADR-0377 決定 14）。
 */
async function skillAccount(
  name: string, soul: string, role: "normal" | "admin" = "admin",
): Promise<{ email: string; token: string }> {
  const adminToken = await adminLogin();
  await createSoul(adminToken, soul, [...SOUL_TOOLS, "request_skill_install"]);
  const email = `activity-${name}@touka.io`;
  await createUser(adminToken, email, PASSWORD, [soul], role);
  return { email, token: await login(email, PASSWORD) };
}

test.describe("技能安裝視窗", () => {
  test.beforeEach(() => writeSandboxConfig(MARKET_FILENAME, SKILL_MARKET));
  test.afterEach(() => removeSandboxConfig(MARKET_FILENAME));

  test("看不見的字畫成記號、參數的分界看得出來，用 API 拒絕收掉", async ({ page }, info) => {
    const { email, token } = await skillAccount("skill-window", "SkillWindowSoul");
    await seedChats(token, [{ id: "skill-window", title: "技能安裝視窗", agentId: "SkillWindowSoul", updatedAt: 1 }]);
    await loginInBrowser(page, email, PASSWORD);
    try {
      await clickChatInList(page, "技能安裝視窗");
      await sendMessage(page, skillInstallRequest(MARKET_SKILL_SHOWN));
      const dialog = page.getByRole("dialog");
      await expect(dialog).toContainText(MARKET_COMMAND_ON_WINDOW, { timeout: 30_000 });
      await expect(dialog).toContainText(MARKET_NAME_ON_WINDOW);
      await expectNoRawCharacters(dialog, MARKET_HIDDEN_CODES);
      await shot(page, info, "skill-window", dialog);

      const adminToken = await adminLogin();
      const request = (await terminalHistory(adminToken)).findLast(
        (event) => event.type === "skill_install_approval_request" && event.skill_id === MARKET_SKILL_SHOWN,
      );
      expect(request?.id).toBeTruthy();
      // 先關視窗再拒絕：拒絕送到之後視窗可能自己收掉，那時再按會撲空
      await dialog.getByRole("button", { name: "下次再說", exact: true }).click();
      await expect(page.getByRole("dialog")).toHaveCount(0);
      await rejectTerminalApproval(adminToken, String(request?.id));
      await expect(afterToolReply(page)).toBeVisible({ timeout: 30_000 });
      expect(await lastToolResultForModel()).toContain("Rejected");
    } finally {
      await Promise.allSettled([stopChat(token, "skill-window")]);
    }
    await expect.poll(async () => (await sessionActivity(token)).streams).toEqual([]);
  });

  test("參數夾著換頁字元時不跳視窗、不安裝，模型收到畫不出來的拒絕", async ({ page }, info) => {
    const { email, token } = await skillAccount("skill-unshowable", "SkillUnshowableSoul");
    await seedChats(token, [{ id: "skill-unshowable", title: "畫不出來的技能", agentId: "SkillUnshowableSoul", updatedAt: 1 }]);
    await loginInBrowser(page, email, PASSWORD);
    try {
      await clickChatInList(page, "畫不出來的技能");
      await sendMessage(page, skillInstallRequest(MARKET_SKILL_UNSHOWABLE));
      await expect(afterToolReply(page)).toBeVisible({ timeout: 30_000 });
      await expect(page.getByRole("dialog")).toHaveCount(0);
      const result = await lastToolResultForModel();
      expect(result).toContain("approval_card_unshowable");
      expect(result).toContain(MARKET_FILENAME);
      await shot(page, info, "skill-unshowable");
    } finally {
      await Promise.allSettled([stopChat(token, "skill-unshowable")]);
    }
    await expect.poll(async () => (await sessionActivity(token)).streams).toEqual([]);
  });

  test("靈魂的主人裡有一般帳號：不列安裝技能的工具，一開始就聽到要找管理員", async ({ page }, info) => {
    const { email, token } = await skillAccount("skill-general", "SkillGeneralSoul", "normal");
    await seedChats(token, [{ id: "skill-general", title: "一般帳號裝技能", agentId: "SkillGeneralSoul", updatedAt: 1 }]);
    await loginInBrowser(page, email, PASSWORD);
    try {
      await clickChatInList(page, "一般帳號裝技能");
      await sendMessage(page, skillInstallRequest(MARKET_SKILL_SHOWN));
      await expect(page.getByRole("main").getByText(FAKE_TEXT_REPLY, { exact: true }).first()).toBeVisible({ timeout: 30_000 });
      await expect(page.getByRole("dialog")).toHaveCount(0);
      await expect(approveButton(page)).toHaveCount(0);
      const call = (await modelCalls()).findLast((one) => !one.reviewer && one.lastText.includes(MARKET_SKILL_SHOWN))!;
      expect(call.tools).toContain("read");
      expect(call.tools).not.toContain("request_skill_install");
      expect(call.systemText).toMatch(/request_skill_install[^\n（]*（原因：[^\n]*請使用者找管理員在設定裡加/);
      await shot(page, info, "skill-general");
    } finally {
      await Promise.allSettled([stopChat(token, "skill-general")]);
    }
    await expect.poll(async () => (await sessionActivity(token)).streams).toEqual([]);
  });
});
