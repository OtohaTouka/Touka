import path from "node:path";
import { expect, test, type Page } from "@playwright/test";
import { newSoulAccount, PASSWORD } from "./lib/activity";
import { adminLogin, createSoul, latestSessionId, localFolders, savedMessages } from "./lib/api";
import { ENV_SANDBOX_ROOT, FAKE_AFTER_TOOL_REPLY, FAKE_TEXT_REPLY, localReadRequest } from "./lib/constants";
import { modelCalls, resetRecorders } from "./lib/control";
import { FakeHelper, newNonce, pairAndConnect } from "./lib/fake_helper";
import { composer, loginInBrowser, openChat, openSideMenu, selectSoul, sendMessage, shot } from "./lib/ui";

// 專案頁選電腦上的資料夾（ADR-0378）：不用在設定頁另外勾靈魂，從專案開的對話就用得到；改回 Touka 裡就用不到。
// 也看：到設定的連結開對分頁、對話裡的 @ 說帶不了、改到電腦上之前說能不能下載。
// 小幫手是假的，資料夾不是任何人電腦上的位置。
const SOUL = "ProjectFolderSoul";
const NAME = "畫圖工具";
const NO_MENTION = "這個專案的檔案在電腦上，不能用 @ 帶進來。";
const NEEDS_LEASE = "要跑程式，請先開租約：在右下角小幫手圖示按右鍵選「開始租約」。";
const open = (name: string, executable: boolean) =>
  ({ name, path: `Z:\\E2E\\${name}`, writable: true, usable: true, executable });

async function openProjects(page: Page): Promise<void> {
  await openSideMenu(page);
  await page.getByRole("menuitem", { name: "專案管理" }).click();
  await expect(page.getByRole("heading", { name: "專案管理" })).toBeVisible();
}

/** 送一句話，回傳模型這次收到的全文。 */
async function told(page: Page, words: string): Promise<string> {
  await resetRecorders();
  await sendMessage(page, words);
  await expect.poll(async () => (await modelCalls()).some(({ turnText }) => turnText.includes(words))).toBe(true);
  return (await modelCalls()).find(({ turnText }) => turnText.includes(words))!.allText;
}

test("在專案頁選電腦上的資料夾：對話馬上用得到；改回 Touka 裡就用不到；小幫手離線不說成沒開放", async ({ page, request }, info) => {
  const admin = await adminLogin();
  await createSoul(admin, SOUL, ["local_files", "local_terminal"]);
  const { token, key } = await pairAndConnect(page, request);
  const helper = new FakeHelper(request, token, key);
  const card = page.locator(".group").filter({ has: page.getByRole("heading", { name: NAME }) });
  const edit = () => page.getByRole("button", { name: `編輯專案 ${NAME}` });
  // 畫面只畫看得到的那幾則，從存檔數
  const answered = async (count: number) => {
    const chat = await latestSessionId(admin);
    await expect.poll(async () => (await savedMessages(admin, chat)).filter((one) => one.role === "assistant").length).toBe(count);
  };
  try {
    await helper.open([open("ComfyUI", true), open("models", false)]);
    await helper.report();
    await openProjects(page);
    await page.getByRole("button", { name: "新增專案" }).click();
    await page.getByRole("radio", { name: "我的電腦上" }).check();
    await page.getByRole("button", { name: "儲存專案" }).click();
    await expect(page.getByRole("alert").filter({ hasText: "請填專案名稱。" })).toBeVisible();
    await page.getByLabel("專案名稱").fill(NAME);
    await page.getByRole("checkbox", { name: /^ComfyUI/ }).check();
    await page.getByRole("checkbox", { name: /^models/ }).check();
    await expect(page.getByText(/用的模型看得懂圖時，也看得到勾起來的資料夾裡的圖片/)).toBeVisible();
    await expect(page.getByRole("group", { name: "主要的" }).getByRole("radio", { name: "ComfyUI" })).toBeChecked();
    await shot(page, info, "form");
    const opened = page.waitForEvent("popup");
    await page.getByRole("link", { name: "打開「本機小幫手」設定（新分頁）" }).click();
    const settings = await opened;
    await expect(settings.getByRole("tab", { name: "本機小幫手" })).toHaveAttribute("aria-selected", "true");
    await shot(settings, info, "settings-tab");
    await settings.close();
    await expect(page.getByLabel("專案名稱")).toHaveValue(NAME); // 填到一半的還在
    await page.getByRole("button", { name: "儲存專案" }).click();
    await expect(card).toContainText("可以跑 Python");
    await expect(card).toContainText("models");
    await expect(card.getByRole("button", { name: /下載/ })).toHaveCount(0);
    await shot(page, info, "card");

    await card.getByRole("button", { name: "開啟專案對話" }).click();
    await expect(page.getByRole("status", { name: new RegExp(`^專案 ${NAME}.*在電腦上`) })).toBeVisible();
    await selectSoul(page, SOUL);
    const toggle = page.getByRole("button", { name: "工具面板", exact: true });
    if ((await toggle.getAttribute("aria-expanded")) !== "true") await toggle.click();
    await page.getByRole("button", { name: "PROJECT", exact: true }).click();
    await expect(page.getByText(NEEDS_LEASE)).toBeVisible();
    await shot(page, info, "panel-no-lease");
    helper.lease = newNonce();
    await helper.report();
    await expect(page.getByText(NEEDS_LEASE)).toHaveCount(0, { timeout: 30_000 });
    const inside = await told(page, "資料夾在哪裡？");
    expect(inside).toMatch(/"ComfyUI" \(this project's main folder\): run programs with local_terminal/);
    expect(inside).toMatch(/"models" \(this project\): read and change files with local_files/);
    await expect(page.getByText(FAKE_TEXT_REPLY)).toHaveCount(1);
    await shot(page, info, "chat");

    // 小幫手 0.19.0 起：不用跑程式，也直接看得到可以跑程式的資料夾（ADR-0353 決定 6 的修訂）；舊的不說看得到
    const looks = /"ComfyUI" [^\n]*local_terminal[^\n]*; look at its files \(list and read only\) with local_files/;
    expect(inside).not.toMatch(looks);
    helper.version = "0.19.0";
    await expect.poll(async () => (await localFolders(admin)).sets_workspaces, { timeout: 30_000 }).toBe(true);
    helper.answers.read = () => ({ status: "ok", data: { text: "FROM_THE_FOLDER", size: 15 } });
    expect(await told(page, localReadRequest("ComfyUI/main.py"))).toMatch(looks);
    await expect.poll(async () => (await modelCalls()).some((one) => one.lastText.includes("FROM_THE_FOLDER"))).toBe(true);
    expect(helper.jobs.map(({ action, args }) => ({ action, args }))).toEqual([{ action: "read", args: { path: "ComfyUI/main.py" } }]);
    await expect(page.getByText(FAKE_AFTER_TOOL_REPLY)).toBeVisible();
    await shot(page, info, "looked");

    await composer(page).pressSequentially("看 @notes.md");
    await expect(page.getByText(NO_MENTION).and(page.locator("[aria-hidden]"))).toBeVisible();
    await shot(page, info, "mention-note");
    await resetRecorders();
    await composer(page).press("Enter"); // 說明開著也送得出去
    await expect(page.getByText(`沒有附上：notes.md。${NO_MENTION}`)).toBeVisible();
    await answered(3);
    expect((await modelCalls()).filter((one) => !one.reviewer)[0].lastText).not.toContain("[Attached file:");

    await openProjects(page);
    await card.hover();
    await edit().click();
    await page.getByRole("radio", { name: "Touka 裡" }).check();
    await page.getByLabel("Touka 裡的資料夾路徑 (絕對路徑)").fill(path.join(process.env[ENV_SANDBOX_ROOT]!, "project-folders"));
    await expect(page.getByText(/^電腦上的檔案不會搬過來/)).toBeVisible();
    await shot(page, info, "back-to-touka");
    await page.getByRole("button", { name: "儲存專案" }).click();
    await expect(card).toContainText("project-folders");
    await page.locator('aside [role="treeitem"][aria-current]').click();
    expect(await told(page, "現在還用得到嗎？")).not.toContain("<local_folders>");
    await answered(4);

    await openProjects(page);
    await card.hover();
    await edit().click();
    await page.getByRole("radio", { name: "我的電腦上" }).check();
    await page.getByRole("checkbox", { name: /^ComfyUI/ }).check();
    await expect(page.getByText(/^Touka 裡的檔案不會搬過去/)).toBeVisible();
    await expect(page.getByText(/^現在不能從這裡下載：只有專用空間/)).toBeVisible();
    await expect(page.getByText(/請自己從登記的位置「.*project-folders」複製。$/)).toBeVisible();
    await shot(page, info, "before-leaving");
    await page.getByRole("button", { name: "儲存專案" }).click();
    await expect(card).toContainText("可以跑 Python");
  } finally {
    await helper.stop();
  }
  await expect(page.getByText(/小幫手.*(離線|沒有連線|沒連上)/).first()).toBeVisible({ timeout: 90_000 });
  await expect(card).toContainText("ComfyUI");
  await expect(card).not.toContainText("現在沒有開放");
  await shot(page, info, "offline");
});

test("一般使用者：看不到電腦上的選項，也不問小幫手", async ({ page }, info) => {
  const { email } = await newSoulAccount(await adminLogin(), "ProjectFolderUser", []);
  const asked: string[] = [];
  page.on("request", (sent) => { if (sent.url().includes("/local-bridge/")) asked.push(sent.url()); });
  await loginInBrowser(page, email, PASSWORD);
  await openChat(page);
  await openProjects(page);
  await page.getByRole("button", { name: "新增專案" }).click();
  await page.getByRole("radio", { name: "用現成的資料夾" }).check();
  await expect(page.getByLabel("Touka 裡的資料夾路徑 (絕對路徑)")).toBeVisible();
  await expect(page.getByRole("radio", { name: "我的電腦上" })).toHaveCount(0);
  expect(asked).toEqual([]);
  await shot(page, info, "plain-user");
});
