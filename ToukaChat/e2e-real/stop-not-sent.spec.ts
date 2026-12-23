import { expect, test } from "@playwright/test";
import { newSoulAccount, PASSWORD, seedChats } from "./lib/activity";
import { adminLogin } from "./lib/api";
import { WEB_ORIGIN } from "./lib/constants";
import { holdModelCall, modelHolding, releaseModel } from "./lib/control";
import { clickChatInList, composer, loginInBrowser, sendMessage, shot } from "./lib/ui";

// 停止沒有送到後端：畫面先停了，靈魂其實還在做。要說出來、不會自己消失；旁邊可以再停一次，
// 重新整理後也接得回那一輪、停得掉。
const STOP = /\/v1\/ui\/sessions\/[^/]+\/stop(\?|$)/;

for (const way of ["again", "reload"] as const) {
  test(`停止沒送到會說出來，之後停得掉（${way}）`, async ({ browser }, info) => {
    const soul = `StopNotSent${way === "again" ? "A" : "B"}`;
    const title = `停不掉 ${way}`;
    const { email, token } = await newSoulAccount(await adminLogin(), `stop-not-sent-${way}`, [soul]);
    await seedChats(token, [{ id: `stop-not-sent-${way}`, title, agentId: soul, updatedAt: 1 }]);
    const context = await browser.newContext({ baseURL: WEB_ORIGIN, locale: "zh-TW" });
    try {
      const page = await context.newPage();
      await loginInBrowser(page, email, PASSWORD);
      await clickChatInList(page, title);
      const stop = page.getByTitle("停止", { exact: true });
      const again = page.getByRole("button", { name: "再停一次" });
      const notice = page.getByText("停止沒有送到，靈魂可能還在做。");

      await holdModelCall(1);
      await sendMessage(page, "幫我整理一下");
      await modelHolding();
      await page.route(STOP, (route) => route.abort("connectionrefused"));
      await stop.click();
      await expect(notice).toBeVisible();
      await shot(page, info, way);

      const answered = page.waitForResponse((response) => STOP.test(response.url()));
      if (way === "again") {
        // 還是送不到：再說一次
        const tried = page.waitForEvent("requestfailed", (request) => STOP.test(request.url()));
        await again.click();
        await tried;
        await expect(notice).toHaveCount(1);
        await page.unroute(STOP);
        await again.click();
        await expect(page.getByText("已經停下來了。")).toBeVisible();
      } else {
        await page.unroute(STOP);
        // 不等 networkidle：接回的串流一直開著
        await page.reload();
        await composer(page).waitFor();
        await expect(stop).toBeVisible({ timeout: 20_000 });
        await stop.click();
        await expect(stop).toHaveCount(0);
      }
      expect((await answered).status()).toBe(200);
      await expect(notice).toHaveCount(0);
    } finally {
      await releaseModel();
      await context.close();
    }
  });
}
