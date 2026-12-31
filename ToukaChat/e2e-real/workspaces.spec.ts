import { expect, test, type Page } from "@playwright/test";
import { adminLogin, createSoul, localFolders } from "./lib/api";
import { FAKE_TEXT_REPLY } from "./lib/constants";
import { modelCalls, resetRecorders } from "./lib/control";
import { FakeHelper, newNonce, openLocalHelperTab, pairAndConnect, type HelperJob, workspaceStamp } from "./lib/fake_helper";
import { newChatWith, openChat, openSideMenu, selectSoul, sendMessage, shot } from "./lib/ui";

// 從 Touka 設定電腦上的工作區（ADR-0384）：畫面上選好、小幫手只跳一個視窗問要不要、同意了才算。
// 小幫手是假的，資料夾不是任何人電腦上的位置；名稱也別和其他檔的專案用的一樣，不然視窗會多列那個專案。
const place = (name: string) => `Z:\\E2E\\${name}`;
const folder = (name: string, executable = true, writable = true) => ({ name, path: place(name), writable, usable: true, executable });

async function askToAdd(page: Page, name: string, level = /^可以跑程式/): Promise<void> {
  await page.getByRole("button", { name: "新增工作區" }).click();
  await page.getByLabel("資料夾路徑").last().fill(`"${place(name)}"`);
  await page.getByRole("dialog").getByRole("radio", { name: level }).check();
}

/** 新增一個要請小幫手建的（ADR-0398）；0.20.0 起預設就是這一種。 */
async function askToMake(page: Page, name: string): Promise<void> {
  await page.getByRole("button", { name: "新增工作區" }).click();
  const form = page.getByRole("dialog");
  await expect(form.getByRole("radio", { name: /^建一個新的/ })).toBeChecked();
  await expect(form.getByRole("radio", { name: /^可以跑程式/ })).toHaveCount(0); // 只有這一種，不用選
  await form.getByLabel("放在哪裡").fill(place(""));
  await form.getByLabel("新資料夾的名稱").fill(name);
}

async function submit(page: Page): Promise<void> {
  await page.getByRole("button", { name: "送到小幫手" }).click();
  // 沒有送出時表單會留著、寫著原因：停在這裡看得到，不要等一件不會來的工作等到逾時
  await expect(page.getByRole("button", { name: "送到小幫手" })).toHaveCount(0);
}

/** 小幫手收到的那一件：核對章和內容；`answer` 是人在視窗按了什麼。 */
function atTheWindow(helper: FakeHelper, answer: object | Promise<object>): Promise<HelperJob> {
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
  expect(workspaceStamp(key, { id: "job-1", args: { ...args, create: true }, decision })).toBe(
    "40926ff6a59a0fa83f126c28cd29dfccb3e5536d2390198e2f39d77a3d0f13a0",
  );
});

test("設定頁新增工作區：同意之後勾的靈魂馬上用得到、沒勾的用不到；放寬要再按一次；拒絕說得出原因", async ({ page, request }, info) => {
  const admin = await adminLogin();
  await createSoul(admin, "PcWorkspaceSoul", ["local_files", "local_terminal"]);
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
    await page.getByRole("dialog").getByRole("checkbox", { name: /^PcWorkspaceSoul/ }).check();
    await shot(page, info, "add");
    const asked = atTheWindow(helper, AGREED);
    await submit(page);
    const job = await asked;
    expect(job.args).toEqual({
      path: place("畫圖環境"), writable: true, executable: true, network: false, python: true, souls: ["PcWorkspaceSoul"],
    });
    await expect(page.getByText(/^「畫圖環境」：小幫手正在檢查和設定/)).toBeVisible();
    await helper.open([], { workspace: { job: job.id, working: true } });
    await shot(page, info, "checking");
    await helper.open([folder("畫圖環境")], { workspace: { job: job.id, working: false } });
    await expect(page.getByText("「畫圖環境」開放好了。")).toBeVisible();
    await expect(page.getByText("可以用的靈魂：PcWorkspaceSoul")).toBeVisible();
    await shot(page, info, "added");

    await page.getByRole("button", { name: "放寬「畫圖環境」的設定" }).click();
    await page.getByRole("checkbox", { name: "可以上網" }).check();
    await expect(page.getByText("打開時，正在這個資料夾裡跑的程式會停。")).toBeVisible();
    await shot(page, info, "widen");
    const rejected = atTheWindow(helper, REJECTED);
    await submit(page);
    expect((await rejected).args).toMatchObject({ network: true, python: false, souls: ["PcWorkspaceSoul"] });
    const why = page.getByText(/^上次送的「畫圖環境」沒有改。你在小幫手按了拒絕/);
    await expect(why).toBeVisible();
    await page.reload();
    await openLocalHelperTab(page);
    await expect(why).toBeVisible(); // 重新整理還看得到
    await shot(page, info, "rejected");

    await openChat(page);
    await newChatWith(page, "PcWorkspaceSoul");
    expect(await told(page, "你看得到哪些資料夾？")).toContain('"畫圖環境"');
    await newChatWith(page, "LeftOutSoul");
    expect(await told(page, "那你看得到哪些資料夾？")).not.toContain('"畫圖環境"');
  } finally {
    await helper.stop();
  }
});

test("請小幫手建一個新資料夾：舊版沒有這一項；同意後不用等十秒就看到在檢查；專案表單也能建", async ({ page, request }, info) => {
  const admin = await adminLogin();
  await createSoul(admin, "NewFolderSoul", ["local_files", "local_terminal"]);
  const { token, key } = await pairAndConnect(page, request);
  const helper = new FakeHelper(request, token, key);
  helper.version = "0.19.0";
  const dialog = page.getByRole("dialog");
  try {
    await helper.open([], {});
    await page.getByRole("button", { name: "新增工作區" }).click();
    await expect(dialog.getByLabel("資料夾路徑")).toBeVisible();
    await expect(dialog.getByRole("radio", { name: /^建一個新的/ })).toHaveCount(0);
    helper.version = "0.20.0"; // 表單開著時更新：還沒動過的換成新的樣子
    await expect(dialog.getByRole("radio", { name: /^建一個新的/ })).toBeChecked();
    await dialog.getByRole("button", { name: "取消" }).click();

    await askToMake(page, "新環境");
    await dialog.getByRole("checkbox", { name: /^NewFolderSoul/ }).check();
    await shot(page, info, "make");
    let agree = () => {};
    const pressed = new Promise<object>((resolve) => { agree = () => resolve(AGREED); });
    const asked = atTheWindow(helper, pressed);
    await submit(page);
    const job = await asked;
    expect(job.args).toEqual({
      path: place("新環境"), writable: true, executable: true, network: false, python: true, souls: ["NewFolderSoul"], create: true,
    });
    await expect(page.getByText(/^「新環境」已經送給小幫手/)).toBeVisible();
    // 先扣著回答，等畫面讀過「還在等」才放行：平常 10 秒才看一次的話，5 秒內看不到
    agree();
    await expect(page.getByText(/^「新環境」：小幫手正在檢查和設定/)).toBeVisible({ timeout: 5_000 });
    await helper.open([folder("新環境")], { workspace: { job: job.id, working: false } });
    await expect(page.getByText("「新環境」開放好了。")).toBeVisible();
    await expect(page.getByText("可以用的靈魂：NewFolderSoul")).toBeVisible();

    await page.goto("/");
    await openSideMenu(page);
    await page.getByRole("menuitem", { name: "專案管理" }).click();
    await page.getByRole("button", { name: "新增專案" }).click();
    await page.getByRole("radio", { name: "我的電腦上" }).check();
    await page.getByLabel("專案名稱").fill("新環境測試");
    await askToMake(page, "Fresh");
    await shot(page, info, "make-from-project");
    const fromProject = atTheWindow(helper, AGREED);
    await submit(page);
    const second = await fromProject;
    expect(second.args).toMatchObject({ path: place("Fresh"), create: true });
    await helper.open([folder("新環境"), folder("Fresh")], { workspace: { job: second.id, working: false } });
    await expect(page.getByRole("checkbox", { name: /^Fresh/ })).toBeChecked();
    await expect(page.getByText("已經勾進這個專案，按「儲存專案」才算。")).toBeVisible();
  } finally {
    await helper.stop();
  }
});

test("順便開租約：先勾好、同一個視窗同意；小幫手說開始了才說開始了，沒開始說得出來；已經有的不再問", async ({ page, request }, info) => {
  await adminLogin();
  const { token, key } = await pairAndConnect(page, request);
  const helper = new FakeHelper(request, token, key);
  helper.version = "0.20.0";
  const dialog = page.getByRole("dialog");
  const lease = dialog.getByRole("checkbox", { name: "順便開始租約（7 天）" });
  try {
    await helper.open([], {});
    await askToMake(page, "還沒回報");
    // 小幫手還沒說過租約怎樣：不能猜
    await expect(lease).toBeDisabled();
    await expect(dialog.getByText(/^現在看不出租約怎麼樣/)).toBeVisible();
    await helper.report();
    await expect(lease).toBeChecked({ timeout: 15_000 }); // 10 秒讀一次
    await expect(lease).toBeEnabled();
    await dialog.getByLabel("新資料夾的名稱").fill("一起開");
    await shot(page, info, "lease-form");
    const first = atTheWindow(helper, AGREED);
    await submit(page);
    const job = await first;
    expect(job.args).toMatchObject({ path: place("一起開"), create: true, start_lease: true });
    await helper.open([], { workspace: { job: job.id, working: true } });
    await expect(page.getByText(/^要停的話，只能在電腦上按/)).toBeVisible();
    await shot(page, info, "lease-checking");
    helper.lease = newNonce();
    await helper.leaseTold();
    await helper.report();
    await helper.open([folder("一起開")], { workspace: { job: job.id, working: false, lease: "started" } });
    await expect(page.getByText("「一起開」開放好了。")).toBeVisible();
    await expect(page.getByText("7 天的租約也開始了。")).toBeVisible();
    // 同一頁的兩句話不能相反：不等平常的 10 秒
    await expect(page.getByText(/^租約開著，還剩/)).toBeVisible({ timeout: 5_000 });
    await shot(page, info, "lease-started");

    // 已經有租約：不問，也不帶
    await askToMake(page, "第二個");
    await expect(dialog.getByRole("checkbox", { name: "放一份 Python" })).toBeVisible();
    await expect(lease).toHaveCount(0);
    const second = atTheWindow(helper, AGREED);
    await submit(page);
    const without = await second;
    expect(without.args).not.toHaveProperty("start_lease");
    await helper.open([folder("一起開"), folder("第二個")], { workspace: { job: without.id, working: false } });
    await expect(page.getByText("「第二個」開放好了。")).toBeVisible();

    // 租約收回了，再一起開；這次小幫手說沒有開始
    helper.lease = null;
    await helper.report();
    await expect(page.getByText(/^現在沒有租約/)).toBeVisible({ timeout: 15_000 });
    await askToMake(page, "第三個");
    await expect(lease).toBeChecked();
    const third = atTheWindow(helper, AGREED);
    await submit(page);
    const last = await third;
    expect(last.args).toMatchObject({ start_lease: true });
    const all = [folder("一起開"), folder("第二個"), folder("第三個")];
    await helper.open(all, { workspace: { job: last.id, working: false, lease: "not_started" } });
    await expect(page.getByText("「第三個」開放好了。")).toBeVisible();
    await expect(page.getByText(/^那時租約沒有一起開始，原因寫在小幫手的視窗/)).toBeVisible();
    await shot(page, info, "lease-not-started");
  } finally {
    await helper.stop();
  }
});

test("手機上按第一個資料夾的「關掉上網」「拿掉」：問題、等待和結果都看得到，不用自己找", async ({ page, request }, info) => {
  await adminLogin();
  const { token, key } = await pairAndConnect(page, request);
  const helper = new FakeHelper(request, token, key);
  helper.version = "0.19.0";
  const folders = ["第一個", "第二個", "第三個", "第四個"].map((name) => folder(name));
  const online = folders.map((one) => one.path);
  try {
    await helper.open(folders, { online });
    const first = page.getByRole("listitem").filter({ hasText: place("第一個") });
    await expect(first).toContainText("可以上網");
    await page.setViewportSize({ width: 375, height: 812 });
    await expect(page.getByRole("dialog")).toBeVisible(); // 縮成手機寬度會換版面，對話清單的抽屜也會打開
    await page.keyboard.press("Escape");
    await expect(page.getByRole("dialog")).toHaveCount(0);
    let done = () => {};
    helper.answers.revoke = async ({ args }) => {
      expect(args).toEqual({ name: "第一個", path: place("第一個"), change: "no_network" });
      await new Promise<void>((resolve) => { done = resolve; });
      return helper.shrunk({ name: "第一個", network: false });
    };

    const close = page.getByRole("button", { name: "關掉「第一個」上網" });
    await close.click();
    const question = first.getByText(/^確定關掉「第一個」上網/);
    await expect(question).toBeInViewport();
    await expect(question).toBeFocused();
    await expect(page.getByRole("button", { name: "確定" })).toBeInViewport();
    await shot(page, info, "phone-question");
    await page.getByRole("button", { name: "取消" }).click();
    await expect(close).toBeFocused();

    await close.click();
    await page.getByRole("button", { name: "確定" }).click();
    const said = first.getByRole("status").filter({ hasText: "正在請小幫手改" });
    await expect(said).toBeInViewport();
    await expect(said).toBeFocused();
    await expect.poll(() => helper.jobs.length).toBe(1);
    done();
    await expect(first.getByText(/^已關掉「第一個」上網/)).toBeInViewport();
    await helper.open(folders, { online: online.slice(1) });
    await expect(first).toContainText("不能上網");
    await expect(first.getByText(/^已關掉「第一個」上網/)).toBeInViewport();
    await shot(page, info, "phone-closed");

    // 拿掉之後那一列不在了：結果在清單下面，畫面自己跟過去
    helper.answers.revoke = () => helper.shrunk({ name: "第一個", removed: true });
    await page.getByRole("button", { name: "拿掉「第一個」" }).click();
    await page.getByRole("button", { name: "確定" }).click();
    await helper.open(folders.slice(1), { online: online.slice(1) });
    await expect(page.getByText(place("第一個"))).toHaveCount(0);
    const gone = page.getByRole("status").filter({ hasText: "已從開放名單拿掉「第一個」" });
    await expect(gone).toBeInViewport();
    await expect(gone).toBeFocused();
    await shot(page, info, "phone-removed");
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
