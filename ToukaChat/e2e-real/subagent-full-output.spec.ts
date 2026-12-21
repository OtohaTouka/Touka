import { expect, test } from "@playwright/test";
import { adminLogin, createSoul, disableHooks } from "./lib/api";
import { FAKE_AFTER_TOOL_REPLY, LONG_REPLY, LONG_REPLY_HEAD, LONG_REPLY_REQUEST, LONG_REPLY_TAIL } from "./lib/constants";
import { modelCalls, resetRecorders } from "./lib/control";
import { approveButton } from "./lib/hook_checks";
import { loginInBrowser, openChat, reloadAndSettle, selectSoul, sendMessage, shot } from "./lib/ui";

// ADR-0359 PR 1：子代理回得很長時結果欄只放結尾，靈魂用讀取工具拿得到開頭。
const SOUL = "FullOutput";
const READER = "read_subagent_output";
const REQUEST = "E2E_SEQ_FULL_OUTPUT:go 請派子代理再讀全文";
const AGAIN = "E2E_SEQ_READ_AGAIN:go 把它寫的開頭貼給我";

test("子代理回得很長：結果欄只有結尾，靈魂用編號讀得到開頭", async ({ page }, info) => {
  const admin = await adminLogin();
  await disableHooks(admin);
  // 只勾派工：讀取工具跟著它一起開。沒有任務看板就等子代理做完
  await createSoul(admin, SOUL, ["dispatch_subagent"]);
  await resetRecorders();
  await loginInBrowser(page);
  await openChat(page);
  await selectSoul(page, SOUL);

  await sendMessage(page, REQUEST);
  await approveButton(page).click(); // 派工要批准；讀取是唯讀，不再跳卡
  await expect(page.getByText(FAKE_AFTER_TOOL_REPLY)).toHaveCount(1);

  const calls = await modelCalls();
  const own = calls.filter((call) => call.turnText.includes(REQUEST));
  expect(own.map((call) => call.toolResults)).toEqual([0, 1, 2]);
  expect(own.every((call) => call.tools.includes(READER))).toBe(true);
  const [, dispatched, read] = own.map((call) => call.lastText);
  expect(dispatched).toContain(LONG_REPLY_TAIL);
  expect(dispatched).not.toContain(LONG_REPLY_HEAD);
  expect(dispatched).toContain(`"total_chars": ${LONG_REPLY.length}`);
  expect(read).toContain(LONG_REPLY_HEAD);
  expect(read).toContain(LONG_REPLY_TAIL);
  // 子代理自己看不到這個工具
  const sub = calls.filter((call) => call.turnText.includes(LONG_REPLY_REQUEST) && !call.turnText.includes(REQUEST));
  expect(sub.length).toBeGreaterThan(0);
  expect(sub.every((call) => !call.tools.includes(READER))).toBe(true);

  // 重新整理前後，畫面上讀取那一步都看得到開頭
  for (const when of ["live", "reloaded"]) {
    // 兩次工具之間有一段文字，讀取自己一組：先開那一組，再開那一步
    const toggle = page.getByRole("button", { name: `已調用 1 個工具：${READER}` });
    await expect(toggle).toHaveAttribute("aria-expanded", "false");
    await toggle.click();
    await page.getByRole("button", { name: new RegExp(`^已調用：${READER}`) }).click();
    await expect(page.getByText(new RegExp(LONG_REPLY_HEAD)).first()).toBeVisible();
    await shot(page, info, when);
    if (when === "live") await reloadAndSettle(page);
  }

  // 下一輪：工具紀錄只留結果的開頭，編號要從 <continuity> 拿得到
  const nextCalls = async () => (await modelCalls()).filter((call) => call.turnText.includes(AGAIN));
  await sendMessage(page, AGAIN);
  await expect.poll(async () => (await nextCalls()).length).toBe(2); // 捲出去的訊息不在頁面上，不數畫面上有幾則
  const next = await nextCalls();
  expect(next.map((call) => call.toolResults)).toEqual([0, 1]);
  expect(next[1].lastText).toContain(LONG_REPLY_HEAD);
});
