import { expect, test, type Page, type TestInfo } from "@playwright/test";
import { adminLogin, createChat, createSoul, disableHooks, removeSkill, saveSkill, savedMessages } from "./lib/api";
import { FAKE_AFTER_TOOL_REPLY, SKILL_REFERENCE, SKILL_WITH_FILES } from "./lib/constants";
import { modelCalls, resetRecorders, writeSkillFile } from "./lib/control";
import { approveButton } from "./lib/hook_checks";
import { clickChatInList, loginInBrowser, reloadAndSettle, sendMessage, shot } from "./lib/ui";

// 技能找得到、開了就能用（ADR-0387）：靈魂開一個帶附檔的技能，同一輪就拿到說明、位置與清單，照那個位置
// 讀得到參考檔；下一輪起說明和清單在系統提示裡，各只有一份。沙盒沒有執行器，所以這裡看的是「和 Touka
// 同一台」的說法；隔離裡讀得到、改不了由 tests/docker/executor_check.py 驗。

const SOUL = "SkillFilesSoul";
const CHAT = "開技能讀參考檔的對話";
const REQUEST = "E2E_SEQ_OPEN_SKILL:go 請用技能畫一張圖";
const NEXT = "實際驗證：下一輪";
const HOW = "E2E-SKILL-HOW: read the reference before you draw.";
const REFERENCE_TEXT = "E2E-REFERENCE-TEXT: the head is one seventh of the height.";
const SCRIPT = "scripts/draw.py";
const FILES = "<skill_files>";
const STEP_NAMES = ["activate_skill", "execute_command"];

const ownCalls = async () => (await modelCalls()).filter((call) => !call.reviewer);
const times = (text: string, part: string) => text.split(part).length - 1;

/** 淺色、深色、手機 375 寬各一張；手機上不能撐出橫向捲軸。換寬度整頁會重新掛上，步驟要再打開一次。 */
async function lookAt(page: Page, info: TestInfo): Promise<void> {
  const step = page.getByText(HOW).first();
  for (const theme of ["light", "dark"]) {
    await page.evaluate((newValue) => window.dispatchEvent(new StorageEvent("storage", { key: "touka_theme_mode", newValue })), theme);
    await expect(page.locator("html")).toHaveClass(new RegExp(`(^| )${theme}( |$)`));
    await shot(page, info, theme, step);
  }
  await page.setViewportSize({ width: 375, height: 812 });
  await expect(page.getByRole("dialog")).toBeVisible(); // 對話清單的抽屜
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await openStep(page, STEP_NAMES[0]);
  await expect(step).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
  await shot(page, info, "dark-phone-375", step);
}

/** 打開某一步，看得到工具的結果。 */
async function openStep(page: Page, tool: string): Promise<void> {
  const group = page.getByRole("button", { name: `已調用 1 個工具：${tool}` });
  if ((await group.getAttribute("aria-expanded")) === "false") await group.click();
  await page.getByRole("button", { name: new RegExp(`^已調用：${tool}`) }).click();
}

test("開技能：同一輪拿到說明、位置與清單，讀得到參考檔；下一輪各只有一份", async ({ page }, info) => {
  const admin = await adminLogin();
  await disableHooks(admin);
  await saveSkill(admin, SKILL_WITH_FILES, "實際驗證：帶參考檔的畫圖技能", HOW);
  try {
    writeSkillFile(SKILL_WITH_FILES, SKILL_REFERENCE, `${REFERENCE_TEXT}\n`);
    writeSkillFile(SKILL_WITH_FILES, SCRIPT, "print('drawn')\n");
    writeSkillFile(SKILL_WITH_FILES, ".touka_source.json", "{}");
    await createSoul(admin, SOUL, ["activate_skill", "execute_command"]);
    await createChat(admin, { id: "skill-files-chat", title: CHAT, agentId: SOUL });
    await loginInBrowser(page);
    await resetRecorders();
    await clickChatInList(page, CHAT);

    await sendMessage(page, REQUEST);
    for (const calls of [1, 2]) {
      // 開技能、讀檔各要人按一次（Manual）
      await expect.poll(async () => (await ownCalls()).length).toBe(calls);
      await approveButton(page).click();
    }
    await expect(page.getByText(FAKE_AFTER_TOOL_REPLY)).toHaveCount(1);
    await expect(page.getByTitle("停止", { exact: true })).toHaveCount(0);

    const [before, opened, read] = await ownCalls();
    expect(before.allText).toContain(SKILL_WITH_FILES); // 正向對照：調度員列得出這個技能
    expect(before.allText).not.toContain(HOW);
    expect(before.allText).not.toContain(FILES);
    expect(opened.lastRole).toBe("tool");
    expect(opened.lastText).toContain(HOW);
    expect(opened.lastText).toContain(`${FILES}\n`);
    expect(opened.lastText).toContain(`\n- ${SKILL_REFERENCE}\n- ${SCRIPT}\n`);
    expect(opened.lastText).toContain("You can read them with execute_command, several files in one call.");
    expect(opened.lastText).not.toContain(".touka_source.json");
    expect(opened.lastText).not.toContain("skill-copies"); // 複製一次的教法只在執行器裡說（ADR-0388）
    expect(read.lastText).toContain(REFERENCE_TEXT);

    for (const when of ["live", "reloaded"]) {
      for (const tool of STEP_NAMES) await openStep(page, tool);
      await expect(page.getByText(HOW).first()).toBeVisible();
      await expect(page.getByText(REFERENCE_TEXT).first()).toBeVisible();
      await shot(page, info, when, page.getByText(HOW).first());
      if (when === "live") await reloadAndSettle(page);
    }

    await resetRecorders();
    await sendMessage(page, NEXT);
    await expect.poll(async () => (await ownCalls()).length).toBe(1);
    const [next] = await ownCalls();
    expect(times(next.systemText, HOW)).toBe(1);
    expect(times(next.systemText, `${FILES}\n`)).toBe(1);
    expect(next.systemText).toContain(`\n- ${SKILL_REFERENCE}\n- ${SCRIPT}\n`);
    await expect.poll(async () => (await savedMessages(admin, "skill-files-chat")).length).toBeGreaterThanOrEqual(4);
    await reloadAndSettle(page);
    for (const tool of STEP_NAMES) await openStep(page, tool);
    await lookAt(page, info);
  } finally {
    await removeSkill(admin, SKILL_WITH_FILES); // 後端是整批共用的：留著的話別支的系統提示會多一行
  }
});
