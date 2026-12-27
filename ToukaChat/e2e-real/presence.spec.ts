import { expect, test, type Page } from "@playwright/test";
import { newSoulAccount, PASSWORD, seedChats } from "./lib/activity";
import { adminLogin } from "./lib/api";
import { WEB_ORIGIN } from "./lib/constants";
import { holdModelCall, modelHolding, releaseModel } from "./lib/control";
import { clickChatInList, composer, loginInBrowser, sendMessage, shot } from "./lib/ui";

// ADR-0366：「在場」看你最後一次操作。快滿 1 小時時對話下方先提醒、給「我還在」；重新整理後接回串流，
// 倒數從伺服器給的「還有幾秒」接著算，重播的舊事件不會把它設回去；按「我還在」重新計時，提醒收起來，
// 不送訊息也不插話。

/** 接回串流的兩個入口：把「還有幾秒」改成 2 分鐘，模擬快到點的一輪（不等一小時）。 */
const RESUME_URLS = /\/v1\/ui\/(streams\/active|sessions\/[^/]+\/stream\/state)(\?|$)/;
const NEAR_LAPSE_SECONDS = 120;

function nearLapse(body: unknown): unknown {
  if (Array.isArray(body)) return body.map(nearLapse);
  if (body && typeof body === "object") {
    return Object.fromEntries(
      Object.entries(body).map(([key, value]) => [
        key,
        key === "lapse_in_seconds" && typeof value === "number" ? NEAR_LAPSE_SECONDS : nearLapse(value),
      ]),
    );
  }
  return body;
}

async function rewriteResume(page: Page): Promise<void> {
  await page.route(RESUME_URLS, async (route) => {
    const response = await route.fetch();
    await route.fulfill({ response, json: nearLapse(await response.json()) });
  });
}

test("快滿 1 小時時提醒，重新整理後照樣倒數，按「我還在」就收起來", async ({ browser }, info) => {
  const soul = "PresenceSoul";
  const { email, token } = await newSoulAccount(await adminLogin(), "presence", [soul]);
  await seedChats(token, [{ id: "presence-chat", title: "在場", agentId: soul, updatedAt: 1 }]);
  const context = await browser.newContext({ baseURL: WEB_ORIGIN, locale: "zh-TW" });
  try {
    const page = await context.newPage();
    await loginInBrowser(page, email, PASSWORD);
    await clickChatInList(page, "在場");

    await holdModelCall(1);
    await sendMessage(page, "幫我看一下專案");
    await modelHolding();
    const stillHere = page.getByRole("button", { name: "我還在", exact: true });
    // 剛送出：還有快 1 小時，不提醒
    await expect(page.getByTitle("停止", { exact: true })).toBeVisible();
    await expect(stillHere).toHaveCount(0);

    await rewriteResume(page);
    // 不等 networkidle：接回的串流一直開著，等它會等到模型被放掉
    await page.reload();
    await composer(page).waitFor();
    const reminder = page.getByRole("status").filter({ hasText: "再 2 分鐘沒操作" });
    await expect(reminder).toBeVisible();
    await expect(stillHere).toBeVisible();
    await shot(page, info, "reminder");

    await page.unroute(RESUME_URLS);
    const touched = page.waitForResponse(
      (response) => /\/v1\/ui\/sessions\/[^/]+\/presence\?/.test(response.url()) && response.request().method() === "POST",
    );
    // 按「我還在」只重新計時：不送訊息、不插話
    const spoken: string[] = [];
    page.on("request", (request) => {
      if (request.method() === "POST" && /\/(interjections|chat\/completions|messages)(\?|$)/.test(request.url())) {
        spoken.push(request.url());
      }
    });
    await stillHere.click();
    const response = await touched;
    expect(response.status()).toBe(200);
    const body = (await response.json()) as { lapse_in_seconds: number; touch: number };
    expect(body.touch).toBe(1);
    expect(body.lapse_in_seconds).toBeGreaterThan(3500);
    await expect(stillHere).toHaveCount(0);
    await shot(page, info, "after-still-here");

    await releaseModel();
    await expect(page.getByTitle("停止", { exact: true })).toHaveCount(0, { timeout: 30_000 });
    await expect(stillHere).toHaveCount(0);
    expect(spoken).toEqual([]);
  } finally {
    await context.close();
  }
});
