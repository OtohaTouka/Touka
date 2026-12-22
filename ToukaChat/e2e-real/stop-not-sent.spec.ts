import { expect, test } from "@playwright/test";
import { newSoulAccount, PASSWORD, seedChats } from "./lib/activity";
import { adminLogin } from "./lib/api";
import { WEB_ORIGIN } from "./lib/constants";
import { holdModelCall, modelHolding, releaseModel } from "./lib/control";
import { clickChatInList, composer, loginInBrowser, sendMessage, shot } from "./lib/ui";

// 停止沒有送到後端：畫面先停了，靈魂其實還在做。要說出來、不會自己消失；重新整理後接回那一輪，
// 停止鈕還在，再按一次就真的停。
const STOP = /\/v1\/ui\/sessions\/[^/]+\/stop(\?|$)/;
const TITLE = "停不掉";

test("停止沒送到會說出來，重新整理後還能再停一次", async ({ browser }, info) => {
  const soul = "StopNotSentSoul";
  const { email, token } = await newSoulAccount(await adminLogin(), "stop-not-sent", [soul]);
  await seedChats(token, [{ id: "stop-not-sent-chat", title: TITLE, agentId: soul, updatedAt: 1 }]);
  const context = await browser.newContext({ baseURL: WEB_ORIGIN, locale: "zh-TW" });
  try {
    const page = await context.newPage();
    await loginInBrowser(page, email, PASSWORD);
    await clickChatInList(page, TITLE);
    const stop = page.getByTitle("停止", { exact: true });
    const notice = page.getByText("停止沒有送到，靈魂可能還在做。", { exact: false });

    await holdModelCall(1);
    await sendMessage(page, "幫我整理一下");
    await modelHolding();
    await page.route(STOP, (route) => route.abort("connectionrefused"));
    await stop.click();
    await expect(notice).toBeVisible();
    await shot(page, info, "not-sent");

    await page.unroute(STOP);
    // 不等 networkidle：接回的串流一直開著
    await page.reload();
    await composer(page).waitFor();
    await expect(stop).toBeVisible({ timeout: 20_000 });
    const answered = page.waitForResponse((response) => STOP.test(response.url()));
    await stop.click();
    expect((await answered).status()).toBe(200);
    await expect(stop).toHaveCount(0);
    await expect(notice).toHaveCount(0);
  } finally {
    await releaseModel();
    await context.close();
  }
});
