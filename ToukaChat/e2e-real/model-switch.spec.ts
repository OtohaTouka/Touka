import { expect, test } from "@playwright/test";
import { adminLogin, createSoul } from "./lib/api";
import { FAKE_MODEL_ID, FAKE_TEXT_REPLY } from "./lib/constants";
import { modelCalls, resetRecorders } from "./lib/control";
import { loginInBrowser, newChatWith, selectSoul, sendMessage, setChatAsHome, shot, switchToAuto } from "./lib/ui";

// 和靈魂聊過的對話換成一般模型：下一則就由新選的回（以前那一則仍帶著靈魂的人設）。家對話綁著它的靈魂，
// 不讓換（以前換了會存不進去）。

const PERSONA = "實際驗證用"; // createSoul 寫的人設

test("換模型：一般對話下一則就換；家對話不讓換，照樣能聊", async ({ page }, info) => {
  const admin = await adminLogin();
  await createSoul(admin, "SwitchSoul", []);
  await loginInBrowser(page);
  const picker = page.getByRole("combobox", { name: "選擇模型" });
  const ask = async (text: string) => {
    await resetRecorders();
    await sendMessage(page, text);
    await expect.poll(async () => (await modelCalls()).length).toBe(1);
    await expect(page.getByRole("button", { name: "傳送" })).toBeVisible(); // 這一輪收完了
    return (await modelCalls())[0].allText;
  };

  await newChatWith(page, "SwitchSoul");
  expect(await ask("第一則")).toContain(PERSONA);
  await selectSoul(page, FAKE_MODEL_ID);
  await switchToAuto(page); // 切模式會更新對話清單：選好的模型不跳回去
  await expect(picker).toContainText(FAKE_MODEL_ID);
  const switched = await ask("換了之後");
  expect(switched).toContain("換了之後");
  expect(switched).not.toContain(PERSONA);

  await newChatWith(page, "SwitchSoul");
  await ask("家的第一則");
  await setChatAsHome(page);
  await picker.click();
  await page.getByRole("option", { name: FAKE_MODEL_ID }).click();
  await expect(page.getByText(/這段是 SwitchSoul 的家對話/)).toBeVisible();
  await expect(picker).toContainText("SwitchSoul");
  await shot(page, info, "home");
  expect(await ask("家的第二則")).toContain(PERSONA);
  await expect(page.getByText(/對話尚未保存/)).toHaveCount(0);
  await expect(page.getByText(FAKE_TEXT_REPLY).last()).toBeVisible();
});
