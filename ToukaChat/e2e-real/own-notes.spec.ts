import { expect, test, type Page, type TestInfo } from "@playwright/test";
import { adminLogin, createSoul, disableHooks } from "./lib/api";
import { FAKE_AFTER_TOOL_REPLY, NOTE_AFTER, NOTE_BEFORE } from "./lib/constants";
import { modelCalls, resetRecorders } from "./lib/control";
import { loginInBrowser, newChatWith, sendMessage, shot, switchToAuto } from "./lib/ui";

// ADR-0401：靈魂記下他說的話，系統核對過才寫「主人說的」；他改了主意，舊的那句留著、接在同一條。
const SOUL = "NotesSoul";

/** 在新的對話裡說一句，等靈魂用完工具；回傳這一輪每個工具結果。 */
async function say(page: Page, info: TestInfo, step: string, words: string): Promise<string[]> {
  await newChatWith(page, SOUL);
  await switchToAuto(page); // 記東西在 Manual 要人按
  await sendMessage(page, words);
  await expect(page.getByText(FAKE_AFTER_TOOL_REPLY, { exact: true })).toBeVisible();
  await shot(page, info, step);
  const [, ...results] = (await modelCalls()).filter((call) => call.turnText.includes(words)).map((call) => call.lastText);
  return results;
}

test("他說過的記成主人說的；改了主意之後只看到新的，舊的那句一字不差還查得到", async ({ page }, info) => {
  const admin = await adminLogin();
  await disableHooks(admin);
  await createSoul(admin, SOUL, ["memory_tools"]);
  await resetRecorders();
  await loginInBrowser(page);

  const [saved] = await say(page, info, "saved", "E2E_SEQ_NOTE_SAVE:go 我現在晨跑都在河濱公園，一次五公里");
  expect(saved).toMatch(/\(ID: fact_\w+\)/);
  expect(saved).not.toContain("分不清是誰說的");

  const [found] = await say(page, info, "found", "E2E_SEQ_NOTE_FIND:go 我平常在哪裡晨跑");
  expect(found).toContain(NOTE_BEFORE);
  expect(found).toContain("[主人說的]");

  const [, changed] = await say(page, info, "changed", "E2E_SEQ_NOTE_CHANGE:go 我晨跑改到學校操場了，一次三公里");
  expect(changed).toMatch(/取代 fact_\w+.*\(ID: fact_\w+\)/); // 沙盒沒有嵌入模型，語意索引「稍後補上」
  expect(changed).not.toContain("分不清是誰說的");

  const [now, whole] = await say(page, info, "history", "E2E_SEQ_NOTE_FIND:go 我後來改去哪裡晨跑");
  expect(now).toContain(NOTE_AFTER);
  expect(now).not.toContain(NOTE_BEFORE);
  expect(whole).toContain(NOTE_AFTER);
  expect(whole).toContain(`「${NOTE_BEFORE}」`);
});
