import fs from "node:fs";
import path from "node:path";
import { expect, test, type Page } from "@playwright/test";
import { adminLogin, createChat, createProject, createSoul } from "./lib/api";
import { FAKE_AFTER_TOOL_REPLY, FAKE_MODEL_ID, FAKE_TEXT_REPLY, FAKE_VISION_MODEL_ID, localReadRequest, projectReadRequest } from "./lib/constants";
import { modelCalls, resetRecorders } from "./lib/control";
import { FakeHelper, pairAndConnect } from "./lib/fake_helper";
import { SandboxRepo } from "./lib/git";
import { clickChatInList, loginInBrowser, sendMessage, shot } from "./lib/ui";

// 靈魂用 read 讀專案裡的圖（ADR-0363 PR 3a）：看得到圖的模型，下一次請求裡就有那張圖；
// 看不到圖的只拿到一句話。畫面上都不會出現圖的內容（base64）。
// 用 local_files 讀電腦上的圖（ADR-0399）也一樣；看不到的，小幫手不會被要。小幫手是假的。

const RED_1X1 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4z8AAAAMBAQDJ/pLvAAAAAElFTkSuQmCC";
const FOLDER = "workspace/see-images-project";
const PROJECT = "see-images-project";
const SEEING = "看得到圖的對話";
const BLIND = "看不到圖的對話";
const SEED_EPOCH_MS = 1_790_000_000_000;

/** 在這段對話請靈魂讀圖，回模型最後一次收到的全部文字。 */
async function askToRead(page: Page, title: string, reply: string, request = projectReadRequest("shot.png")): Promise<string> {
  await resetRecorders();
  await clickChatInList(page, title);
  await sendMessage(page, request);
  await expect(page.getByText(reply).first()).toBeVisible();
  await expect(page.getByTitle("停止", { exact: true })).toHaveCount(0, { timeout: 30_000 });
  await expect(page.locator("body")).not.toContainText(RED_1X1);
  return (await modelCalls()).filter((call) => !call.reviewer).at(-1)?.allText ?? "";
}

test("讀專案裡的圖：看得到圖的模型收到圖，看不到的收到一句話", async ({ page }, info) => {
  const admin = await adminLogin();
  const repo = new SandboxRepo(FOLDER);
  fs.writeFileSync(path.join(repo.root, "shot.png"), Buffer.from(RED_1X1, "base64"));
  await createProject(admin, PROJECT, "看圖專案", FOLDER);
  for (const [agentId, title, model] of [["SeeingSoul", SEEING, FAKE_VISION_MODEL_ID], ["BlindSoul", BLIND, FAKE_MODEL_ID]]) {
    await createSoul(admin, agentId, ["read"], model);
    await createChat(admin, { id: `see-images-${agentId}`, title, agentId, projectId: PROJECT, updatedAt: SEED_EPOCH_MS });
  }
  await loginInBrowser(page);

  // 圖在工具結果後面的一則 user 訊息裡，所以假模型當成使用者說話來回
  expect(await askToRead(page, SEEING, FAKE_TEXT_REPLY)).toContain(`data:image/png;base64,${RED_1X1}`);
  await shot(page, info, "seeing");

  const blind = await askToRead(page, BLIND, FAKE_AFTER_TOOL_REPLY);
  expect(blind).toContain("not known to accept images");
  expect(blind).not.toContain(RED_1X1);
  await shot(page, info, "blind");
});

test("讀電腦上的圖：看得到圖的模型收到圖，看不到的小幫手不會被要", async ({ page, request }, info) => {
  const admin = await adminLogin();
  const [seeing, blind] = ["看得到電腦上的圖", "看不到電腦上的圖"];
  for (const [agentId, title, model] of [["PcSeeingSoul", seeing, FAKE_VISION_MODEL_ID], ["PcBlindSoul", blind, FAKE_MODEL_ID]]) {
    await createSoul(admin, agentId, ["local_files"], model);
    await createChat(admin, { id: `see-images-${agentId}`, title, agentId, updatedAt: SEED_EPOCH_MS });
  }
  const { token, key } = await pairAndConnect(page, request);
  const helper = new FakeHelper(request, token, key);
  helper.version = "0.20.0";
  helper.answers.read = ({ args }) => args.pictures === true
    ? { status: "ok", data: { picture: RED_1X1, size: 69 } }
    : { status: "refused", code: "not_text", message: "That file is not plain text." };
  try {
    const photos = { name: "Photos", path: "Z:\\E2E\\Photos", writable: false, usable: true, executable: false };
    await helper.open([photos]);
    const note = page.getByText(/用的模型看得懂圖時，也看得到裡面的圖片/);
    await expect(note).toBeVisible();
    await shot(page, info, "settings", note);
    await page.getByRole("button", { name: "選哪些靈魂可以用「Photos」" }).click();
    for (const soul of ["PcSeeingSoul", "PcBlindSoul"]) {
      await page.getByRole("checkbox", { name: soul }).click();
      await expect(page.getByText(new RegExp(`^可以用的靈魂：.*${soul}`))).toBeVisible();
    }

    const asked = localReadRequest("Photos/out.png");
    expect(await askToRead(page, seeing, FAKE_TEXT_REPLY, asked)).toContain(`data:image/png;base64,${RED_1X1}`);
    await expect(page.getByText(/out\.png/).first()).toBeVisible();
    await shot(page, info, "pc-seeing");
    // 圖只在那一則回覆裡：同一段對話再說一句，就不再帶
    await resetRecorders();
    const next = "剛才那張圖不用管了";
    await sendMessage(page, next);
    await expect.poll(async () => (await modelCalls()).some((call) => call.turnText.includes(next))).toBe(true);
    expect((await modelCalls()).map((call) => call.allText).join("")).not.toContain(RED_1X1);
    await expect(page.getByTitle("停止", { exact: true })).toHaveCount(0, { timeout: 30_000 });

    const told = await askToRead(page, blind, FAKE_AFTER_TOOL_REPLY, asked);
    expect(told).toContain("If it is a picture: the current model is not known to accept images");
    expect(told).not.toContain(RED_1X1);
    await shot(page, info, "pc-blind");
    expect(helper.jobs.map(({ args }) => args)).toEqual([{ path: "Photos/out.png", pictures: true }, { path: "Photos/out.png" }]);
  } finally {
    await helper.stop();
  }
});
