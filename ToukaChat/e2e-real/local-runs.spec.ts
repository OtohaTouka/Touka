import { expect, test, type APIRequestContext, type Page, type TestInfo } from "@playwright/test";
import { PASSWORD, row, seedChats } from "./lib/activity";
import { adminLogin, createProject, createSoul, createUser, disableHooks, placeProject } from "./lib/api";
import { FAKE_KEY_IN_OUTPUT, localRunRequest } from "./lib/constants";
import { modelCalls, resetRecorders } from "./lib/control";
import { connectedText, FakeHelper, newNonce, pairAndConnect, program, runStamp, type HelperJob } from "./lib/fake_helper";
import { afterToolReply, approveButton, lastToolResultForModel } from "./lib/hook_checks";
import { clickChatInList, composer, openChat, sendMessage, shot } from "./lib/ui";

// 在使用者電腦上跑程式（ADR-0353 PR 7b）：設定頁的租約與在跑的程式，以及對話裡「在等小幫手」。
// 測試扮小幫手，不跑真的程式；資料夾是假的，不是任何人電腦上的位置。
const STOP = /\/v1\/local-bridge\/runs\/stop$/;
const GAMES = { name: "Games", path: "Z:\\E2E\\Games", writable: true, usable: true, executable: true };
const NO_LEASE = /^現在沒有租約，靈魂不能在你的電腦上跑程式/;
const LEASE_ON = /^租約開著，還剩/;

/** 配對、假小幫手開著，做完一定停掉它。 */
async function withHelper(page: Page, request: APIRequestContext, act: (helper: FakeHelper) => Promise<void>): Promise<void> {
  const { token, key } = await pairAndConnect(page, request);
  const helper = new FakeHelper(request, token, key);
  try {
    await act(helper);
  } finally {
    await helper.stop();
  }
}

function stopButton(page: Page) {
  return page.getByRole("button", { name: /^停止/ });
}

/** 在設定頁勾哪個靈魂能用「Games」（ADR-0376）：開放了也要勾，它才用得到。 */
async function letUse(page: Page, soul: string): Promise<void> {
  await page.getByRole("button", { name: "選哪些靈魂可以用「Games」" }).click();
  await page.getByRole("checkbox", { name: soul }).click();
  await expect(page.getByText(new RegExp(`^可以用的靈魂：.*${soul}`))).toBeVisible(); // 前面的測試勾過的也會記得
}

async function shotOf(page: Page, info: TestInfo, step: string, text: string | RegExp): Promise<void> {
  await shot(page, info, step, page.getByText(text).first());
}

test("小幫手還不能跑程式時說清楚；能跑了就說沒有租約、怎麼開", async ({ page, request }, info) => {
  await withHelper(page, request, async (helper) => {
    helper.version = "0.11.0";
    await expect(page.getByText(connectedText("0.11.0"))).toBeVisible();
    await expect(page.getByText(/這一版小幫手還不能跑程式/)).toBeVisible();
    await expect(page.getByText("裝好之後你要做的")).toHaveCount(0);
    await shotOf(page, info, "cannot-run", /這一版小幫手還不能跑程式/);

    helper.version = "0.18.0";
    await expect(page.getByText(/^看不到租約現在怎麼樣/)).toBeVisible();
    await helper.report();
    await expect(page.getByText(NO_LEASE)).toBeVisible();
    await expect(page.getByText("清單上沒有在跑的程式。")).toBeVisible();
    await expect(page.getByText("（做完了）")).toHaveCount(0);
    await shotOf(page, info, "no-lease", NO_LEASE);
  });
});

test("租約：開著、暫停、要求結束、小幫手說結束了", async ({ page, request }, info) => {
  await createSoul(await adminLogin(), "LeaseSoul", ["local_terminal"]);
  await withHelper(page, request, async (helper) => {
    const lease = newNonce();
    helper.lease = lease;
    await helper.open([GAMES]);
    await helper.report();
    await expect(page.getByText(LEASE_ON)).toBeVisible();
    await expect(page.getByText("（做完了）")).toHaveCount(1);
    await expect(page.getByText("還沒選靈魂，現在誰都不能用。")).toBeVisible();
    await letUse(page, "LeaseSoul");
    await expect(page.getByText("（做完了）")).toHaveCount(2); // 開放好、也選了靈魂才算
    await shotOf(page, info, "souls", "可以用的靈魂：LeaseSoul");
    await page.getByRole("checkbox", { name: "LeaseSoul" }).click(); // 拿掉
    await expect(page.getByText("還沒選靈魂，現在誰都不能用。")).toBeVisible();
    await expect(page.getByText("（做完了）")).toHaveCount(1);
    await expect(page.getByText("可以跑程式", { exact: true })).toBeVisible();
    await expect(page.getByRole("button", { name: /改成只能看$/ })).toHaveCount(0);
    await shotOf(page, info, "on", LEASE_ON);
    await shotOf(page, info, "folder-rules", /不要用你自己的身分執行/);

    // 暫停中：輪詢不帶租約，只有回報說得出來
    helper.lease = null;
    await helper.report({ lease: { state: "paused", id: lease, remaining_seconds: 3600, paused: ["lease_no_contact"] } });
    await expect(page.getByText(/^租約暫停中.*小幫手現在沒連上 Touka/)).toBeVisible();
    await shotOf(page, info, "paused", /^租約暫停中/);

    await page.getByRole("button", { name: "結束租約" }).click();
    await page.getByRole("button", { name: "確定", exact: true }).click();
    // 小幫手還沒說結束，畫面就不能說結束了
    await expect(page.getByText(/^已經要求結束，正在等小幫手說結束了/)).toBeVisible();
    await expect.poll(() => helper.endAsked).toBe(lease);
    await expect(page.getByText(NO_LEASE)).toHaveCount(0);
    await shotOf(page, info, "ending", /^已經要求結束/);

    await helper.report({ lease: { last_end: { id: lease, reason: "touka" } } });
    await expect(page.getByText("上一個租約是從 Touka 結束的。")).toBeVisible();
    await expect(page.getByText(NO_LEASE)).toBeVisible();
    await shotOf(page, info, "ended", NO_LEASE);
  });
});

test("在跑的程式：看得到是什麼、停得掉；金鑰不顯示，視窗在等人時只提示", async ({ page, request }, info) => {
  await withHelper(page, request, async (helper) => {
    helper.lease = newNonce();
    const command = `python main.py --key ${FAKE_KEY_IN_OUTPUT}`;
    const failed = program({ job: "job-0", run: "run-0", command: "build.exe", code: 3, why: "ended", ended_seconds_ago: 60 });
    await helper.report({ running: [program({ command, subfolder: "src", stopping: false, starting: false })], recent: [failed] });
    const running = page.getByRole("listitem").filter({ hasText: "python main.py" });
    await expect(running).toContainText("LocalRunSoul・小幫手看到的標題・Games\\src");
    await expect(running).toContainText("YOLO 直接跑・已經跑了 1 分");
    await expect(page.locator("body")).not.toContainText(FAKE_KEY_IN_OUTPUT);
    await expect(page.getByRole("listitem").filter({ hasText: "build.exe" })).toContainText("跑完了，但失敗（結束碼 3）");
    await expect(stopButton(page)).toHaveCount(1); // 跑完的沒有
    await shotOf(page, info, "running", "python main.py");

    helper.answers = { run_stop: () => ({ status: "ok", data: { stopped: true, by_person: false } }) };
    await stopButton(page).click();
    await expect(page.getByText(/^「python main.py.*小幫手收到了，正在停。$/)).toBeVisible();
    await expect(stopButton(page)).toBeDisabled();
    // Touka 沒起過這個程式：兩個編號都填畫面上的那個，小幫手兩邊都找
    expect(helper.jobs.map(({ action, args }) => [action, args])).toEqual([["run_stop", { run: "job-1", job: "job-1" }]]);
    const stopped = program({ command: "python main.py", code: null, why: "withdrawn", ended_seconds_ago: 1 });
    await helper.report({ recent: [stopped, failed], waiting: "another-job" });
    await expect(running).toContainText("Touka 叫它停下");
    await expect(page.getByText("小幫手的視窗正在等你決定，請到小幫手看。")).toBeVisible();
    await expect(stopButton(page)).toHaveCount(0);
    await expect(page.getByText(/小幫手收到了/)).toHaveCount(0); // 怎麼停的寫在那一列
    await shotOf(page, info, "stopped", /Touka 叫它停下/);
  });
});

test("停止沒有送到、還沒確認、之後斷線：各說各的，不說停掉了", async ({ page, request }, info) => {
  await withHelper(page, request, async (helper) => {
    helper.lease = newNonce();
    await helper.report({ running: [program({ stopping: false, starting: true })] });
    await expect(page.getByText("YOLO 直接跑・還沒開始")).toBeVisible();
    await page.route(STOP, (route) => route.abort("connectionrefused"));
    await stopButton(page).click();
    await expect(page.getByText(/^「a.exe」：不確定停止有沒有送到/)).toBeVisible();
    await expect(stopButton(page)).toBeEnabled();
    expect(helper.jobs).toEqual([]);
    await shotOf(page, info, "not-sent", /不確定停止有沒有送到/);

    await page.unroute(STOP);
    helper.answers = { run_stop: () => ({ status: "error", code: "helper_busy", message: "Busy." }) };
    await stopButton(page).click();
    await expect(page.getByText(/^「a.exe」：已經去說了，但小幫手還沒確認/)).toBeVisible();
    await expect(page.getByText(/小幫手收到了/)).toHaveCount(0);
    await shotOf(page, info, "not-confirmed", /已經去說了/);

    // 人不用再按：Touka 自己再送，小幫手這次停了
    const before = helper.jobs.length;
    helper.answers = { run_stop: () => ({ status: "ok", data: { stopped: true, by_person: false } }) };
    await expect.poll(() => helper.jobs.length).toBeGreaterThan(before);
    await helper.report({ recent: [program({ code: null, why: "withdrawn", ended_seconds_ago: 1 })] });
    await expect(page.getByText(/Touka 叫它停下/)).toBeVisible();

    // 還沒確認時小幫手就斷了：程式可能還在跑，回答與「看不到」都要留在畫面上
    await helper.report({ running: [program({ job: "job-2", run: "run-2", command: "b.exe", stopping: false, starting: false })] });
    helper.answers = { run_stop: () => ({ status: "error", code: "helper_busy", message: "Busy." }) };
    await stopButton(page).click();
    await expect(page.getByText(/^「b.exe」：已經去說了/)).toBeVisible();
    await helper.stop();
    await expect(page.getByText(/^已配對，但小幫手沒有連上/)).toBeVisible({ timeout: 60_000 });
    await expect(page.getByText(/^看不到有沒有程式在跑.*可能還在跑/)).toBeVisible();
    await expect(page.getByText(/^看不到租約現在怎麼樣/)).toBeVisible();
    await expect(page.getByText(/^「b.exe」：已經去說了/)).toBeVisible();
    await expect(page.getByText(/^「a.exe」/)).toHaveCount(0); // 早就停掉的不再說
    await shotOf(page, info, "offline", /^看不到有沒有程式在跑/);
  });
});

test("靈魂還有別的擁有者：不給它用，但它知道原因、說得出怎麼辦", async ({ page, request }, info) => {
  const token = await adminLogin();
  await disableHooks(token);
  await resetRecorders();
  await createSoul(token, "SharedRunSoul", ["local_terminal"]);
  await createUser(token, "shared-run-soul@touka.io", PASSWORD, ["SharedRunSoul"]);
  await seedChats(token, [{ id: "shared-run", title: "共用的靈魂", agentId: "SharedRunSoul", updatedAt: 1 }]);
  await withHelper(page, request, async (helper) => {
    helper.lease = newNonce();
    await helper.open([GAMES]);
    await helper.report();
    await expect(page.getByText(LEASE_ON)).toBeVisible(); // 小幫手這邊什麼都好了
    await expect(page.getByText(/靈魂如果還有別的擁有者，不能用你的電腦/)).toBeVisible();
    await shotOf(page, info, "steps", /靈魂如果還有別的擁有者/);

    await openChat(page);
    await clickChatInList(page, "共用的靈魂");
    await sendMessage(page, "可以在我的電腦上跑程式嗎？");
    await expect.poll(async () => (await modelCalls()).filter((call) => call.turnText.includes("可以在我的電腦上跑程式嗎")).length).toBeGreaterThan(0);
    const call = (await modelCalls()).find(({ turnText }) => turnText.includes("可以在我的電腦上跑程式嗎"))!;
    expect(call.tools).not.toContain("local_terminal");
    expect(call.allText).toMatch(/local_terminal[^\n]*這個靈魂還有別的擁有者/);
    expect(call.allText).toContain("請他換一個只有自己擁有的靈魂");
    expect(helper.jobs).toEqual([]);
  });
});

test("從對話跑：畫面與側欄說在等小幫手，重新整理還在；按了之後看得到輸出", async ({ page, request }, info) => {
  const token = await adminLogin();
  await disableHooks(token);
  await resetRecorders();
  await createSoul(token, "LocalRunSoul", ["local_terminal"]);
  await createSoul(token, "UnpickedSoul", ["local_terminal"]);
  await seedChats(token, [
    { id: "local-run", title: "跑遊戲", agentId: "LocalRunSoul", updatedAt: 2 },
    { id: "not-picked", title: "沒有選的靈魂", agentId: "UnpickedSoul", updatedAt: 1 },
  ]);
  await withHelper(page, request, async (helper) => {
    const output = Buffer.from("e2e 完成\n");
    let press = () => {};
    const pressed = new Promise<void>((resolve) => { press = resolve; });
    let asked: HelperJob | undefined;
    const run = "A".repeat(22); // 真的執行編號這麼長：之後幾輪的歷史只留結果的前 80 字
    helper.answers = {
      run: async (job) => {
        asked = job;
        await pressed;
        await helper.confirm(job);
        return { status: "ok", data: { run, decided_by: "helper_window" } };
      },
      run_output: ({ args }) => {
        const data = output.subarray(Number(args.start));
        return { status: "ok", data: { data: data.toString("base64"), next: output.length, running: false, code: 0, why: "ended", cut: false } };
      },
    };
    helper.lease = newNonce();
    await helper.open([GAMES], { online: [GAMES.path] });
    await helper.report();
    await expect(page.getByText(LEASE_ON)).toBeVisible(); // 這一輪開始時就要有租約
    await letUse(page, "LocalRunSoul");

    // 沒有選的靈魂：同一個人、同一個資料夾，沒有工具，但知道要請他做什麼
    await openChat(page);
    await clickChatInList(page, "沒有選的靈魂");
    await sendMessage(page, "這個靈魂可以跑程式嗎？");
    const asking = async () => (await modelCalls()).find(({ turnText }) => turnText.includes("這個靈魂可以跑程式嗎"));
    await expect.poll(asking).toBeTruthy();
    const unpicked = (await asking())!;
    expect(unpicked.tools).not.toContain("local_terminal");
    expect(unpicked.allText).toMatch(/local_terminal[^\n]*還沒有給這個靈魂用/);
    expect(unpicked.allText).not.toContain("Games"); // 資料夾的名稱也不說

    await clickChatInList(page, "跑遊戲");
    await sendMessage(page, localRunRequest("Games"));
    const waiting = page.getByText("等你到小幫手按：local_terminal");
    const mark = row(page, "跑遊戲，等您處理").getByTestId("session-status-awaiting");
    await expect(waiting).toBeVisible();
    await expect(mark).toBeVisible();
    const where = page.getByText("你的電腦・隔離在「Games」");
    await expect(where).toBeVisible();
    expect(await where.evaluate((node) => node.scrollWidth <= node.clientWidth)).toBe(true); // 沒有被參數擠到看不見
    await expect(approveButton(page)).toHaveCount(0); // 要在小幫手按，網頁不能有核准卡
    const first = (await modelCalls()).find(({ turnText }) => turnText.includes(localRunRequest("Games")))!;
    expect(first.allText).toMatch(/<local_folders>[^]*"Games": run programs with local_terminal \(they may reach the internet\)/); // 不用先問就知道有這個資料夾、能不能上網
    expect(asked?.args).toMatchObject({ folder: "Games", command: "python -", input: "print('e2e')", lease: helper.lease });
    expect(asked?.decision).toMatchObject({ decided_by: "helper_prompt", signature: runStamp(helper.key, asked!) });
    await shot(page, info, "waiting");

    await page.reload(); // 不等 networkidle：接回的串流一直開著
    await composer(page).waitFor();
    await expect(waiting).toBeVisible();
    await expect(mark).toBeVisible();

    press();
    await expect(afterToolReply(page)).toBeVisible({ timeout: 60_000 });
    await expect(waiting).toHaveCount(0);
    await expect(mark).toHaveCount(0);
    expect(await lastToolResultForModel()).toContain("ended with exit code 0");
    await page.getByRole("button", { name: /^已調用 1 個工具/ }).click();
    await page.getByRole("button", { name: /已調用：local_terminal/ }).click();
    await expect(page.getByText(/e2e 完成/)).toBeVisible();
    await shot(page, info, "done");

    // 之後改成不能上網：下一輪的名單照新的說，上一次的結果還寫著那時可以，對得出前後
    await helper.open([GAMES], { online: [] });
    await sendMessage(page, "現在連得出去嗎？");
    const next = async () => (await modelCalls()).find(({ turnText }) => turnText.includes("現在連得出去嗎"));
    await expect.poll(next).toBeTruthy();
    const told = (await next())!.allText;
    expect(told).toMatch(/<local_folders>[^]*"Games": run programs with local_terminal \(they cannot reach the internet: it is off for this folder(?: \(since [\d/: ]+\))?\)/); // 剛改的會多寫從什麼時候起（ADR-0397）
    expect(told).toContain(`→ 成功：Run ${run} (internet on) ended with exit code 0.`);
  });
});

test("專案選了電腦上的資料夾：從專案開的對話才用得到；改回 Touka 裡，正在跑的馬上停", async ({ page, request }, info) => {
  const project = ["e2e-games", "遊戲專案"] as const;
  const token = await adminLogin();
  await disableHooks(token);
  await resetRecorders();
  await createSoul(token, "ProjectRunSoul", ["local_terminal"]);
  await createProject(token, ...project, "e2e-games");
  await seedChats(token, [
    { id: "games-inside", title: "專案裡的對話", agentId: "ProjectRunSoul", projectId: project[0], updatedAt: 2 },
    { id: "games-outside", title: "直接找靈魂", agentId: "ProjectRunSoul", updatedAt: 1 },
  ]);
  const asked = async (text: string) => {
    await expect.poll(async () => (await modelCalls()).some(({ turnText }) => turnText.includes(text))).toBe(true);
    return (await modelCalls()).find(({ turnText }) => turnText.includes(text))!;
  };
  await withHelper(page, request, async (helper) => {
    let over = false;
    helper.answers = {
      run: async (job) => {
        await helper.confirm(job);
        return { status: "ok", data: { run: "run-games", decided_by: "helper_window" } };
      },
      run_output: ({ args }) => {
        const ended = over ? { running: false, code: null, why: "withdrawn" } : { running: true, code: null, why: null };
        return { status: "ok", data: { data: "", next: Number(args.start), cut: false, ...ended } };
      },
      run_stop: () => {
        over = true;
        return { status: "ok", data: { stopped: true, by_person: false } };
      },
    };
    helper.lease = newNonce();
    await helper.open([GAMES]);
    await helper.report();
    await expect(page.getByText(LEASE_ON)).toBeVisible();
    await expect(page.getByText(/^可以用的靈魂：.*ProjectRunSoul/)).toHaveCount(0); // 沒有勾它，只靠專案
    await placeProject(token, ...project, { computer: ["Games"] });
    // 設定頁說是哪個專案；要拿掉資料夾之前也說
    await expect(page.getByText(/專案「遊戲專案」的對話(也)?能用。/)).toBeVisible({ timeout: 20_000 });
    await expect(page.getByText(/誰都不能用/)).toHaveCount(0);
    await page.getByRole("button", { name: "拿掉「Games」" }).click();
    await expect(page.getByText("專案「遊戲專案」也不再用它；之後重新開放，要在專案裡再選一次。")).toBeVisible();
    await shot(page, info, "used-by-project");
    await page.getByRole("button", { name: "取消", exact: true }).click();

    await openChat(page);
    await clickChatInList(page, "直接找靈魂");
    await sendMessage(page, "不在專案裡可以跑嗎？");
    const outside = await asked("不在專案裡可以跑嗎");
    expect(outside.tools).not.toContain("local_terminal");
    expect(outside.allText).not.toContain("Games");

    await clickChatInList(page, "專案裡的對話");
    await sendMessage(page, localRunRequest("Games"));
    const inside = await asked(localRunRequest("Games"));
    expect(inside.allText).toMatch(/"Games" \(this project's main folder\): run programs with local_terminal/);
    await expect.poll(() => helper.jobs.some(({ action }) => action === "run_output"), { timeout: 30_000 }).toBe(true);
    await shot(page, info, "running");

    // 還在跑的時候專案改回 Touka 裡：不用等這一輪結束
    const left = await placeProject(token, ...project, { touka: "e2e-games" });
    expect(left).toMatchObject({ still_stopping: 0 });
    expect(helper.jobs.filter(({ action }) => action === "run_stop").map(({ args }) => args.run)).toEqual(["run-games"]);
    await expect(afterToolReply(page)).toBeVisible({ timeout: 60_000 });
    await shot(page, info, "stopped");

    await sendMessage(page, "改回來之後還能跑嗎？");
    const after = await asked("改回來之後還能跑嗎");
    expect(after.tools).not.toContain("local_terminal");
    expect(after.allText).not.toMatch(/<local_folders>/);
  });
});
