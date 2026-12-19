import { expect, test, type FrameLocator, type Page } from "@playwright/test";
import { newSoulAccount, PASSWORD, seedChats } from "./lib/activity";
import { adminLogin } from "./lib/api";
import { ARTIFACT_GAME_REQUEST, WEB_ORIGIN } from "./lib/constants";
import { clickChatInList, composer, loginInBrowser, openArtifactsPanel, reloadAndSettle, sendMessage, shot } from "./lib/ui";

// 彩排前（game-preview-e2e）：成品區裡的小遊戲在真的 Touka 網頁玩得動（ADR-0295 實際驗證；預覽框與檢查回報見
// ADR-0339）。畫布在動；點一下預覽之後鍵盤只進遊戲、Touka 頁面收不到；空白鍵不讓框捲動（原尺寸模式才量得到，
// 縮放模式的 body 本來就捲不動）；重新整理後打開成品區、點一下還能玩。「這次檢查」只看載入後的開頭。

const FRAME = 'iframe[title="Web Artifact"]';
const NO_ERROR = "這次檢查：沒有錯誤";

/** 等這一輪真的結束：停止鈕只在送出中出現。 */
async function replyDone(page: Page): Promise<void> {
  await expect(page.getByTitle("停止", { exact: true })).toHaveCount(0, { timeout: 30_000 });
}

/** 遊戲這次載入的編號（框重掛就換）。 */
async function runOf(game: FrameLocator): Promise<string> {
  return (await game.locator("#run").textContent()) ?? "";
}

async function framesOf(game: FrameLocator): Promise<number> {
  return Number(((await game.locator("#frames").textContent()) ?? "").replace("frames=", ""));
}

async function scrollOf(game: FrameLocator): Promise<{ y: number; height: number }> {
  return game.locator("body").evaluate(() => ({ y: window.scrollY, height: window.innerHeight }));
}

/** Touka 頁面（框外）收到幾次 keydown；capture 模式，比頁面自己的處理先算到。 */
async function installTopKeyCounter(page: Page): Promise<void> {
  await page.evaluate(() => {
    const top = window as unknown as { __e2eTopKeys: number };
    top.__e2eTopKeys = 0;
    window.addEventListener("keydown", () => { top.__e2eTopKeys += 1; }, true);
  });
}

async function topKeys(page: Page): Promise<number> {
  return page.evaluate(() => (window as unknown as { __e2eTopKeys: number }).__e2eTopKeys);
}

/** 從 Touka 頁面點框本身的左上角（點框裡的元素會先被捲進畫面），確認焦點進了框。 */
async function focusGame(page: Page, game: FrameLocator): Promise<void> {
  await page.locator(FRAME).click({ position: { x: 30, y: 30 } });
  await expect(page.locator(FRAME)).toBeFocused();
  await expect.poll(() => game.locator("body").evaluate(() => document.hasFocus())).toBe(true);
}

test("成品區的小遊戲：畫布在動、點了才收鍵、空白鍵不捲動、重新整理後還能玩", async ({ browser }, info) => {
  const soul = "ArtifactGameSoul";
  const { email, token } = await newSoulAccount(await adminLogin(), "artifact-game", [soul]);
  await seedChats(token, [{ id: "artifact-game", title: "小遊戲", agentId: soul, updatedAt: 1 }]);
  const context = await browser.newContext({ baseURL: WEB_ORIGIN, locale: "zh-TW" });
  try {
    const page = await context.newPage();
    await loginInBrowser(page, email, PASSWORD);
    await clickChatInList(page, "小遊戲");
    const game = page.frameLocator(FRAME);

    // 1. 縮放模式：畫面出來、檢查沒有錯誤（回覆結束時框會重掛一次，結束後才開始量）
    await sendMessage(page, ARTIFACT_GAME_REQUEST);
    await expect(game.locator("#hint")).toBeVisible({ timeout: 30_000 });
    await replyDone(page);
    await expect(page.getByText(NO_ERROR)).toBeVisible({ timeout: 30_000 });
    // codeblock-collapse：對話裡的 game.html 收起來只顯示前 15 行，預覽照樣用全文（遊戲程式多半在第 15 行之後）
    await expect(page.getByRole("button", { name: /^展開（共 \d+ 行）$/ })).toHaveAttribute("aria-expanded", "false");

    // 2. 畫布在動：格數變多、畫布像素和前一次不同（CI 無頭模式不假設每秒 60 格）
    const firstFrames = await framesOf(game);
    await expect.poll(() => framesOf(game), { timeout: 15_000 }).toBeGreaterThan(firstFrames + 5);
    const firstPixels = await game.locator("canvas").evaluate((c) => (c as HTMLCanvasElement).toDataURL());
    await expect
      .poll(() => game.locator("canvas").evaluate((c) => (c as HTMLCanvasElement).toDataURL()), { timeout: 15_000 })
      .not.toBe(firstPixels);
    await shot(page, info, "fit-running");

    // 3. 切到原尺寸（縮放模式 body overflow:hidden，捲不動）：框會重掛，等 run 換了、檢查又沒有錯誤
    const fitRun = await runOf(game);
    await page.getByRole("button", { name: "原尺寸", exact: true }).click();
    await expect
      .poll(async () => {
        const current = await runOf(game);
        return /^run=\d+$/.test(current) && current !== fitRun;
      }, { timeout: 30_000 })
      .toBe(true);
    await expect(page.getByText(NO_ERROR)).toBeVisible({ timeout: 30_000 });
    const run = await runOf(game);

    // 4. 還沒點預覽：焦點在輸入框，按鍵留在 Touka 頁面，遊戲一次都沒收到。這一步是對照組（證明框外的計數器
    //    數得到、給第 5 步一個起點）；焦點是這裡明確放回輸入框的，不驗「框載入或重掛時不搶焦點」
    await installTopKeyCounter(page);
    await composer(page).focus();
    await expect(composer(page)).toBeFocused();
    await page.keyboard.press("ArrowLeft");
    await page.keyboard.press("ArrowRight");
    await expect.poll(() => topKeys(page)).toBe(2);
    await expect(game.locator("#state")).toHaveText("x=0 jumps=0 keys=0");

    // 5. 點一下預覽：按鍵只進遊戲，Touka 頁面的計數不變；點之前框沒有捲動
    await focusGame(page, game);
    expect((await scrollOf(game)).y).toBe(0);
    await page.keyboard.press("ArrowRight");
    await page.keyboard.press("ArrowRight");
    await page.keyboard.press("Space");
    await expect(game.locator("#state")).toHaveText("x=2 jumps=1 keys=3");
    expect(await topKeys(page)).toBe(2);

    // 6. 捲動：遊戲不擋 PageDown（反向對照，證明量得到捲動），等捲動停了；只捲了約一頁，空白鍵沒有捲
    await page.keyboard.press("PageDown");
    let last = -1;
    await expect
      .poll(async () => {
        const { y } = await scrollOf(game);
        const settled = y > 0 && y === last;
        last = y;
        return settled;
      }, { timeout: 10_000, intervals: [200] })
      .toBe(true);
    const { y, height } = await scrollOf(game);
    expect(y).toBeLessThan(1.3 * height);
    await shot(page, info, "original-played");

    // 7. 中途與之後 3 秒框都沒有重掛（前面幾步很快，只比一次可能剛好落在兩次重掛之間）
    for (let i = 0; i < 12; i += 1) {
      expect(await runOf(game)).toBe(run);
      await page.waitForTimeout(250);
    }

    // 8. 重新整理：成品區的開關不保留，打開後是新的一次載入，點一下還能玩
    await reloadAndSettle(page);
    await openArtifactsPanel(page);
    await expect(page.getByText(NO_ERROR)).toBeVisible({ timeout: 30_000 });
    await expect
      .poll(async () => {
        const current = await runOf(game);
        return /^run=\d+$/.test(current) && current !== run;
      }, { timeout: 30_000 })
      .toBe(true);
    await focusGame(page, game);
    await page.keyboard.press("ArrowRight");
    await expect(game.locator("#state")).toHaveText("x=1 jumps=0 keys=1");
    await shot(page, info, "after-reload");
  } finally {
    await context.close();
  }
});
