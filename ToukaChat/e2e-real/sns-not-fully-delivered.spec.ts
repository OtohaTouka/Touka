import { expect, test } from "@playwright/test";
import { adminLogin, createChat, createSoul } from "./lib/api";
import { clickChatInList, loginInBrowser, shot } from "./lib/ui";

// ADR-0322、ADR-0327 修訂：外部平台沒有收到整則回覆（一段都沒到、只到一部分、太長省略）時，那一則下面寫
// 「沒有完整送到」，並說對方可能看到多少、可以怎麼做。這裡直接存一段後端標好的對話（真後端讀回、真前端畫），
// 不連 Discord。
const SOUL = "DeliverySoul";
const CHAT = "Discord: 123";

const node = (id: string, parentId: string | null, childrenIds: string[], rest: object) => ({ id, parentId, childrenIds, ...rest });

test("外部平台沒收到整則回覆：那一則寫沒有完整送到 Discord", async ({ page }, info) => {
  const admin = await adminLogin();
  await createSoul(admin, SOUL);
  await createChat(admin, {
    id: "sns-not-fully-delivered",
    title: CHAT,
    agentId: SOUL,
    messages: {
      currentId: "a1",
      messages: {
        u1: node("u1", null, ["a1"], { role: "user", content: "說一個很長的故事" }),
        a1: node("a1", "u1", [], {
          role: "assistant", content: "從前從前。", deliveryFailed: true, deliveryPlatform: "discord",
        }),
      },
    },
  });
  await loginInBrowser(page);
  await clickChatInList(page, CHAT);

  const notice = page.getByTestId("delivery-failed-notice");
  await expect(page.getByText("從前從前。")).toBeVisible();
  await expect(notice).toContainText("這則回覆沒有完整送到 Discord。");
  await shot(page, info, "sns-not-fully-delivered");
  await expect(notice).toContainText("對方可能只看到一部分，或完全沒看到；需要的話，請自己把內容傳給對方。");

  // 語言存在瀏覽器裡（函式庫自己記），換成英文再看一次
  await page.evaluate(() => localStorage.setItem("touka_lang", "en"));
  await page.reload();
  await clickChatInList(page, CHAT);
  await expect(notice).toHaveText(
    "This reply was not fully delivered to Discord. People there may have seen only part of it, or nothing. " +
      "If they need it, send them the text yourself.",
  );
  await shot(page, info, "sns-not-fully-delivered-en");
});
