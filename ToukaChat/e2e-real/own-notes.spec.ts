import { expect, test, type Page, type TestInfo } from "@playwright/test";
import { adminLogin, createSoul, disableHooks } from "./lib/api";
import { FAKE_AFTER_TOOL_REPLY, NOTE_AFTER, NOTE_BEFORE } from "./lib/constants";
import { modelCalls, resetRecorders } from "./lib/control";
import { loginInBrowser, newChatWith, sendMessage, shot, switchToAuto } from "./lib/ui";

// ADR-0401：靈魂記下他說的話，系統核對過才寫「他說的」；他改了主意，舊的那句留著、找的時候一起回來；
// 他叫它忘掉，收起來不列內容，之後放得回來。真的寫成的那幾則，回覆下面有一行灰字（ADR-0403）。
const SOUL = "NotesSoul";

/** 在新的對話裡說一句，等靈魂用完工具；`grey`＝回覆下面那一行（沒寫就是不該有）。回傳這一輪每個工具結果。 */
async function say(page: Page, info: TestInfo, step: string, words: string, grey?: string): Promise<string[]> {
  await newChatWith(page, SOUL);
  await switchToAuto(page); // 記東西在 Manual 要人按
  await sendMessage(page, words);
  await expect(page.getByText(FAKE_AFTER_TOOL_REPLY, { exact: true })).toBeVisible();
  await expect(page.getByTestId("own-notes-line")).toHaveText(grey ? [new RegExp(`^${grey}`)] : []);
  await shot(page, info, step);
  const [, ...results] = (await modelCalls()).filter((call) => call.turnText.includes(words)).map((call) => call.lastText);
  return results;
}

test("他說過的記成他說的；改了之後新的舊的一起回來；忘掉的收起來，放得回來", async ({ page }, info) => {
  const admin = await adminLogin();
  await disableHooks(admin);
  await createSoul(admin, SOUL, ["memory_tools"]);
  await resetRecorders();
  await loginInBrowser(page);

  const [saved] = await say(page, info, "saved", "E2E_SEQ_NOTE_SAVE:go 我現在晨跑都在河濱公園，一次五公里", "記下 1 件");
  expect(saved).toMatch(/\(ID: fact_\w+\)/);
  expect(saved).not.toContain("分不清是誰說的");

  const [found] = await say(page, info, "found", "E2E_SEQ_NOTE_FIND:go 我平常在哪裡晨跑");
  expect(found).toContain(`他說的：「${NOTE_BEFORE}」`);

  const [, changed] = await say(page, info, "changed", "E2E_SEQ_NOTE_CHANGE:go 我晨跑改到學校操場了，一次三公里", "更動 1 件");
  expect(changed).toMatch(/\(ID: fact_\w+\)/);
  expect(changed).not.toContain("分不清是誰說的");

  // 只查一次：舊的在前、新的在後，兩句都一字不差
  const wholeNote = new RegExp(`他說的：「${NOTE_BEFORE}」.*改了[\\s\\S]*他說的：「${NOTE_AFTER}」`);
  const whole = await say(page, info, "history", "E2E_SEQ_NOTE_FIND:go 我後來改去哪裡晨跑");
  expect(whole).toHaveLength(1);
  expect(whole[0]).toMatch(wholeNote);

  const [, forgotten] = await say(page, info, "forgotten", "E2E_SEQ_NOTE_FORGET:go 忘掉我晨跑的事", "收起 1 件");
  expect(forgotten).toContain("收起來了");
  const [hidden] = await say(page, info, "hidden", "E2E_SEQ_NOTE_FIND:go 你還記得我晨跑嗎");
  expect(hidden).toMatch(/他叫你收的 \[ID: fact_\w+\]/);
  for (const words of ["河濱公園", "學校操場", "公里"]) expect(hidden).not.toContain(words);

  await say(page, info, "back", "E2E_SEQ_NOTE_BRING_BACK:go 晨跑那件還是記著好了", "更動 1 件");
  const [again] = await say(page, info, "found again", "E2E_SEQ_NOTE_FIND:go 再說一次我在哪裡晨跑");
  expect(again).toMatch(wholeNote);
});
