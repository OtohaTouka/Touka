import { expect, test, type Page } from "@playwright/test";
import { adminLogin, createSoul, localFolders } from "./lib/api";
import { FAKE_TEXT_REPLY } from "./lib/constants";
import { modelCalls, resetRecorders } from "./lib/control";
import {
  FakeHelper, openLocalHelperTab, pairAndConnect, workspaceStamp, type HelperJob,
} from "./lib/fake_helper";
import { newChatWith, openChat, openSideMenu, selectSoul, sendMessage, shot } from "./lib/ui";

// 從 Touka 設定電腦上的工作區（ADR-0383）：畫面上選好、小幫手只跳一個視窗問要不要、同意了才算。
// 小幫手是假的，資料夾不是任何人電腦上的位置；名稱也別和其他檔的專案用的一樣，不然視窗會多列那個專案。
const place = (name: string) => `Z:\\E2E\\${name}`;
const folder = (name: string, executable = true, writable = true) => ({ name, path: place(name), writable, usable: true, executable });

async function askToAdd(page: Page, name: string, level = /^可以跑程式/): Promise<void> {
  await page.getByRole("button", { name: "新增工作區" }).click();
  await page.getByLabel("資料夾路徑").last().fill(`"${place(name)}"`);
  await page.getByRole("dialog").getByRole("radio", { name: level }).check();
}

const submit = (page: Page) => page.getByRole("button", { name: "送到小幫手" }).click();

/** 小幫手收到的那一件：核對章和內容；`answer` 是人在視窗按了什麼。 */
function atTheWindow(helper: FakeHelper, answer: object): Promise<HelperJob> {
  return new Promise((resolve) => {
    helper.answers.request_workspace = (job) => {
      expect(job.decide_within).toBe(300);
      expect(job.decision.signature).toBe(workspaceStamp(helper.key, job));
      resolve(job);
      return answer;
    };
  });
}

const AGREED = { status: "ok", code: "accepted" };
const REJECTED = { status: "refused", code: "not_opened", message: "The user did not open that folder." };

/** 送一句話，回傳模型這次收到的全文。 */
async function told(page: Page, words: string): Promise<string> {
  await resetRecorders();
  await sendMessage(page, words);
  await expect.poll(async () => (await modelCalls()).some(({ turnText }) => turnText.includes(words))).toBe(true);
  await expect(page.getByText(FAKE_TEXT_REPLY)).toBeVisible();
  return (await modelCalls()).find(({ turnText }) => turnText.includes(words))!.allText;
}

test("工作區設定的章和 Touka、小幫手的固定測資相同", () => {
  const key = Buffer.from(Array.from({ length: 32 }, (_, index) => index));
  const args = { path: "相片/家 2026", writable: true, executable: true, network: false, python: true, souls: ["小明"] };
  const decision = { nonce: "A".repeat(22), decided_by: "owner_request", digest: "", shown: "", signature: "" };
  expect(workspaceStamp(key, { id: "job-1", args, decision })).toBe(
    "9a77aa3ae36b5ce87c48f498a92d995f1d9e6bb003702f9edfa979f1ef57df3c",
  );
});

test("設定頁新增工作區：同意之後勾的靈魂馬上用得到、沒勾的用不到；放寬要再按一次；拒絕說得出原因", async ({ page, request }, info) => {
  const admin = await adminLogin();
  await createSoul(admin, "WorkspaceSoul", ["local_files", "local_terminal"]);
  await createSoul(admin, "LeftOutSoul", ["local_files", "local_terminal"]);
  const { token, key } = await pairAndConnect(page, request);
  const helper = new FakeHelper(request, token, key);
  const add = page.getByRole("button", { name: "新增工作區" });
  try {
    await helper.open([]);
    await expect(page.getByText("請小幫手開放資料夾")).toBeVisible();
    await expect(add).toHaveCount(0); // 0.18.0 還不收
    helper.version = "0.19.0";
    await expect(add).toBeVisible();
    await expect(page.getByText("請小幫手開放資料夾")).toHaveCount(0);

    await askToAdd(page, "畫圖環境");
    await page.getByRole("dialog").getByRole("checkbox", { name: /^WorkspaceSoul/ }).check();
    await shot(page, info, "add");
    const asked = atTheWindow(helper, AGREED);
    await submit(page);
    const job = await asked;
    expect(job.args).toEqual({
      path: place("畫圖環境"), writable: true, executable: true, network: false, python: true, souls: ["WorkspaceSoul"],
    });
    await expect(page.getByText(/^「畫圖環境」：小幫手正在檢查和設定/)).toBeVisible();
    await helper.open([], { workspace: { job: job.id, working: true } });
    await shot(page, info, "checking");
    await helper.open([folder("畫圖環境")], { workspace: { job: job.id, working: false } });
    await expect(page.getByText("「畫圖環境」開放好了。")).toBeVisible();
    await expect(page.getByText("可以用的靈魂：WorkspaceSoul")).toBeVisible();
    await shot(page, info, "added");

    await page.getByRole("button", { name: "放寬「畫圖環境」的設定" }).click();
    await page.getByRole("checkbox", { name: "可以上網" }).check();
    await expect(page.getByText("打開時，正在這個資料夾裡跑的程式會停。")).toBeVisible();
    await shot(page, info, "widen");
    const rejected = atTheWindow(helper, REJECTED);
    await submit(page);
    expect((await rejected).args).toMatchObject({ network: true, python: false, souls: ["WorkspaceSoul"] });
    const why = page.getByText(/^上次送的「畫圖環境」沒有改。你在小幫手按了拒絕/);
    await expect(why).toBeVisible();
    await page.reload();
    await openLocalHelperTab(page);
    await expect(why).toBeVisible(); // 重新整理還看得到
    await shot(page, info, "rejected");

    await openChat(page);
    await newChatWith(page, "WorkspaceSoul");
    expect(await told(page, "你看得到哪些資料夾？")).toContain('"畫圖環境"');
    await newChatWith(page, "LeftOutSoul");
    expect(await told(page, "那你看得到哪些資料夾？")).not.toContain('"畫圖環境"');
  } finally {
    await helper.stop();
  }
});

test("專案表單新增工作區：做好自動勾起來，存了之後專案對話用得到", async ({ page, request }, info) => {
  const admin = await adminLogin();
  await createSoul(admin, "WorkspaceProjectSoul", ["local_files", "local_terminal"]);
  const { token, key } = await pairAndConnect(page, request);
  const helper = new FakeHelper(request, token, key);
  helper.version = "0.19.0";
  const card = page.locator(".group").filter({ has: page.getByRole("heading", { name: "訓練工具" }) });
  try {
    await helper.open([], {});
    await expect.poll(async () => (await localFolders(admin)).sets_workspaces).toBe(true);
    await openSideMenu(page);
    await page.getByRole("menuitem", { name: "專案管理" }).click();
    await page.getByRole("button", { name: "新增專案" }).click();
    await page.getByRole("radio", { name: "我的電腦上" }).check();
    await page.getByLabel("專案名稱").fill("訓練工具");
    await askToAdd(page, "Train");
    await shot(page, info, "project-add");
    const asked = atTheWindow(helper, AGREED);
    await submit(page);
    const job = await asked;
    expect(job.args.souls).toEqual([expect.stringContaining("訓練工具")]);
    await expect(page.getByText(/^先不要儲存，也不要關這張表單/)).toBeVisible();
    await shot(page, info, "project-waiting");
    await helper.open([folder("Train")], { workspace: { job: job.id, working: false } });
    await expect(page.getByRole("checkbox", { name: /^Train/ })).toBeChecked();
    await expect(page.getByText("已經勾進這個專案，按「儲存專案」才算。")).toBeVisible();
    await shot(page, info, "project-ticked");
    await page.getByRole("button", { name: "儲存專案" }).click();
    await expect(card).toContainText("Train");

    await card.getByRole("button", { name: "開啟專案對話" }).click();
    await selectSoul(page, "WorkspaceProjectSoul");
    expect(await told(page, "這個專案的資料夾在哪裡？")).toMatch(/"Train" \(this project's main folder\): look at its files/);
  } finally {
    await helper.stop();
  }
});
