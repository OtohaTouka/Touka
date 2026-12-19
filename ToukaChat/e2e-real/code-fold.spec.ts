import { expect, test, type Locator, type Page } from "@playwright/test";
import { newSoulAccount, PASSWORD, seedChats } from "./lib/activity";
import { adminLogin } from "./lib/api";
import {
  CODE_FOLD_LINES, CODE_FOLD_LONG, CODE_FOLD_REQUEST, CODE_FOLD_SHORT, codeFoldLine, WEB_ORIGIN,
} from "./lib/constants";
import { clickChatInList, loginInBrowser, reloadAndSettle, sendMessage, shot } from "./lib/ui";

// codeblock-collapse：對話裡超過 30 行的程式碼區塊預設只顯示前 15 行，下面有「展開（共 N 行）」；複製用全文；
// 在區塊底下用鍵盤收起（下面還有文字）時回到收起、焦點還在按鈕上；重新整理後回到收起。
// 捲出畫面（Virtuoso 卸載）再回來還記得展開，由 vitest 的重新掛載測試負責：直接設捲動位置在這裡不穩。

const EXPAND = `展開（共 ${CODE_FOLD_LINES} 行）`;

async function replyDone(page: Page): Promise<void> {
  await expect(page.getByTitle("停止", { exact: true })).toHaveCount(0, { timeout: 30_000 });
}

/** 回覆裡的長區塊：`pre` 的上一層是整個區塊。 */
function longBlock(page: Page): Locator {
  return page.locator('[data-index="1"]').locator("pre", { hasText: codeFoldLine(1) }).locator("xpath=..");
}

test("很長的程式碼區塊預設收起：展開、鍵盤收起、複製全文、重新整理後又收起", async ({ browser }, info) => {
  const soul = "CodeFoldSoul";
  const { email, token } = await newSoulAccount(await adminLogin(), "code-fold", [soul]);
  await seedChats(token, [{ id: "code-fold", title: "長程式", agentId: soul, updatedAt: 1 }]);
  const context = await browser.newContext({ baseURL: WEB_ORIGIN, locale: "zh-TW" });
  await context.grantPermissions(["clipboard-read", "clipboard-write"], { origin: WEB_ORIGIN });
  try {
    const page = await context.newPage();
    await loginInBrowser(page, email, PASSWORD);
    await clickChatInList(page, "長程式");
    await sendMessage(page, CODE_FOLD_REQUEST);
    await replyDone(page);

    // 1. 短區塊照舊、沒有按鈕；長區塊只到第 15 行，按鈕寫總行數
    const reply = page.locator('[data-index="1"]');
    const block = longBlock(page);
    const folded = block.getByRole("button", { name: EXPAND });
    const expanded = block.getByRole("button", { name: "收起" });
    await expect(reply.locator("pre", { hasText: CODE_FOLD_SHORT })).toBeVisible();
    await expect(reply.locator("button[aria-expanded]")).toHaveCount(1);
    await expect(folded).toHaveAttribute("aria-expanded", "false");
    await expect(block.locator("pre")).toContainText(codeFoldLine(15));
    await expect(block.locator("pre")).not.toContainText(codeFoldLine(16));
    await shot(page, info, "folded-dark", block);

    // 2. 收起時按複製，拿到的是全部 60 行（Windows 的剪貼簿會把換行存成 CRLF）
    await block.getByTitle("複製代碼").click();
    await expect
      .poll(() => page.evaluate(() => navigator.clipboard.readText().then((text) => text.replace(/\r\n/g, "\n"))))
      .toBe(CODE_FOLD_LONG);

    // 3. 展開看得到最後一行
    await folded.click();
    await expect(expanded).toHaveAttribute("aria-expanded", "true");
    await expect(block.locator("pre")).toContainText(codeFoldLine(CODE_FOLD_LINES));
    await shot(page, info, "expanded-dark", expanded);

    // 4. 捲到區塊底下的按鈕、用鍵盤收起（下面還有很多段文字）：回到收起、焦點還在按鈕上；空白鍵再展開。
    //    對話清單的虛擬捲動關掉了瀏覽器的捲動錨定，收起後畫面停在區塊後面的內容（已知限制），不檢查按鈕在畫面內
    await expanded.focus();
    await page.keyboard.press("Enter");
    await expect(folded).toHaveAttribute("aria-expanded", "false");
    await expect(block.locator("pre")).not.toContainText(codeFoldLine(16));
    await expect(folded).toBeFocused();
    await shot(page, info, "collapsed-from-bottom");
    await page.keyboard.press("Space");
    await expect(expanded).toBeFocused();

    // 5. 重新整理（換成淺色）：回到收起
    await page.evaluate(() => window.localStorage.setItem("touka_theme_mode", "light"));
    await reloadAndSettle(page);
    await expect(folded).toHaveAttribute("aria-expanded", "false");
    await shot(page, info, "folded-light", folded);
  } finally {
    await context.close();
  }
});
