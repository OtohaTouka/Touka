import { expect, type Page } from "@playwright/test";
import { logOut } from "../lib/activity";
import { pngUrl } from "../lib/history";
import { loginInBrowser, newChatWith, openChat, openSideMenu, reloadAndSettle, sendMessage } from "../lib/ui";

// 更新維護者的 Docker 後，照人的走法看一遍（ADR-0344）：排程打得開、說一句話、重新整理還在、傳一張照片。
// 真的那一次由 scripts/after_update_check.py 帶起來；after-update.spec.ts 在沙盒用假模型走同一段。
// 不花錢的先做，任何一步不對就停，後面的不做、也不重試。

export interface Plan {
  soul: string;
  greeting: string;
  photo_question: string;
  /** 看得到照片時回答裡會有的字（正規表示式）。 */
  photo_answer: string;
  max_cost_usd: number;
  /** 第一則超過這個金額就不送第二則。 */
  max_first_cost_usd: number;
}

export interface Step {
  name: string;
  ok: boolean;
  note: string;
}

interface Hooks {
  picture: (name: string) => Promise<void>;
  /** 要送第一則之前叫一次；這一版已經送過就丟出錯誤，一則都不送。 */
  claim: () => void;
}

// 「本回合」整則做完才出現；「本輪合計」每叫完一次工具就更新，也含子代理和整理。取大的那個
const PARTS = /(?:本回合 \S+ tok · |審查員 )\$(\d+(?:\.\d+)?)/g;
const WHOLE = /本輪合計 \$(\d+(?:\.\d+)?)/;
const FINISHED = /本回合 \S+ tok/;
/** 每個動作、每次換頁最多等這麼久；不設的話登入失敗會停在登入頁，等到整個測試逾時。 */
const ACTION_MS = 20_000;
const STOP_MS = 15_000;
const NO_SCHEDULES = "尚未建立任何脈衝排程任務";
const RED: [number, number, number] = [220, 30, 30];
const REPLY_DEADLINE_MS = 150_000;
/** 畫面上既沒有「停止」也沒有花費，過這麼久就當作沒有回覆。 */
const SILENT_MS = 20_000;
const POLL_MS = 500;

/** 帳密不進錯誤訊息，也不留在頁面上：失敗時 Playwright 會把頁面內容寫成檔案。 */
async function signIn(page: Page, email: string, password: string): Promise<void> {
  try {
    await loginInBrowser(page, email, password);
  } catch {
    await page.goto("about:blank");
    throw new Error("測試帳號登入沒有成功");
  }
}

interface ScheduleRow {
  agent_id: string;
  active?: boolean;
  mode?: string;
  once_datetime?: number | null;
}

/** 單次的時間過了就不會再醒，但清單上還是開著的。 */
const willWake = (row: ScheduleRow): boolean => Boolean(row.active) && !(row.mode === "once" && (row.once_datetime ?? 0) <= Date.now());

async function seeSchedules(page: Page, soul: string): Promise<string> {
  const answer = page.waitForResponse(
    (response) => response.url().endsWith("/v1/heartbeat/schedules") && response.request().method() === "GET");
  await openSideMenu(page);
  await page.getByRole("menuitem", { name: "系統脈搏", exact: true }).click();
  const response = await answer;
  if (!response.ok()) throw new Error(`排程讀不到（HTTP ${response.status()}）`);
  const rows = (await response.json()) as ScheduleRow[];
  const shown = rows.length > 0 ? page.getByRole("heading", { name: `Agent: ${rows[0].agent_id}` }).first() : page.getByText(NO_SCHEDULES);
  await expect(shown).toBeVisible();
  if (rows.some((row) => row.agent_id === soul && willWake(row))) throw new Error(`${soul} 有開著的排程，會自己醒來，先不送訊息`);
  return `讀得到（${rows.length} 筆）`;
}

const UNSURE = "；不確定有沒有停，請看一下那段對話";

/** 按停止，並確認後端收到了：只關網頁的話，後端會繼續做、繼續花錢。頁面壞了也要說得出原因。 */
async function pressStop(page: Page): Promise<string> {
  try {
    const stop = page.getByTitle("停止", { exact: true });
    if ((await stop.count()) === 0) return UNSURE;
    const told = page
      .waitForResponse((sent) => sent.request().method() === "POST" && new URL(sent.url()).pathname.endsWith("/stop"), { timeout: STOP_MS })
      .then((sent) => sent.ok(), () => false);
    await stop.click({ timeout: STOP_MS }).catch(() => undefined);
    return (await told) ? "；已按停止" : UNSURE;
  } catch {
    return UNSURE;
  }
}

/** 送一則，等它做完。送出以後任何不對都先按停止。 */
async function ask(page: Page, words: string, limit: number): Promise<{ text: string; cost: number }> {
  // 畫面只留看得到的幾則，不能用「第幾個」數：找這句話後面的那一條花費
  const said = page.getByRole("main").getByText(words, { exact: true }).last();
  const strip = said.locator("xpath=following::*[@data-testid='agent-activity-strip'][1]");
  const stop = page.getByTitle("停止", { exact: true });
  await sendMessage(page, words);
  const started = Date.now();
  let lastSign = started;
  let finished = false;
  try {
    for (;;) {
      const spent = (await strip.allTextContents()).join();
      const parts = [...spent.matchAll(PARTS)].reduce((sum, found) => sum + Number(found[1]), 0);
      const cost = Math.max(parts, Number(WHOLE.exec(spent)?.[1] ?? 0));
      const running = (await stop.count()) > 0;
      finished = FINISHED.test(spent) && !running;
      if (cost > limit) throw new Error(`花了 US$${cost.toFixed(4)}，超過這一則的上限 US$${limit}`);
      if (finished) {
        const bubble = strip.locator("xpath=ancestor::div[contains(@style,'--chat-font-size')][1]");
        return { text: (await bubble.locator(".prose").allInnerTexts()).join("\n").trim(), cost };
      }
      if (await page.getByRole("button", { name: "批准", exact: true }).count()) throw new Error("跳出要人批准的卡片");
      if (running || spent) lastSign = Date.now();
      if (Date.now() - lastSign > SILENT_MS) throw new Error("送出後沒有回覆");
      if (Date.now() - started > REPLY_DEADLINE_MS) throw new Error("等太久還沒回完");
      await page.waitForTimeout(POLL_MS);
    }
  } catch (error) {
    const why = error instanceof Error ? error.message.split("\n")[0] : String(error);
    throw new Error(finished ? why : why + (await pressStop(page)));
  }
}

/** `steps` 由呼叫的人拿著：中途停下來，前面做過的還看得到。 */
export async function afterUpdateCheck(
  page: Page, account: { email: string; password: string }, plan: Plan, steps: Step[], { picture, claim }: Hooks,
): Promise<void> {
  const step = async (name: string, run: () => Promise<string>): Promise<void> => {
    try {
      steps.push({ name, note: await run(), ok: true });
    } catch (error) {
      steps.push({ name, note: String(error instanceof Error ? error.message : error).split("\n")[0], ok: false });
      await picture(`${steps.length}-failed`);
      throw error;
    }
    await picture(String(steps.length));
  };
  let first = { text: "", cost: 0 };
  page.setDefaultTimeout(ACTION_MS);

  await step("登入測試帳號", async () => {
    await signIn(page, account.email, account.password);
    return "進得去";
  });
  await step("打開排程", () => seeSchedules(page, plan.soul));
  await step("說一句話", async () => {
    await openChat(page);
    await newChatWith(page, plan.soul);
    // 新對話是 Manual：要動手的都會先跳卡片，代試只寫得到這段對話和記憶
    await expect(page.getByRole("button", { name: "Manual", exact: true })).toBeVisible();
    claim();
    first = await ask(page, plan.greeting, plan.max_cost_usd);
    if (!first.text) throw new Error("回覆是空的");
    return `有回覆，US$${first.cost.toFixed(4)}`;
  });
  await step("重新整理還在", async () => {
    await reloadAndSettle(page);
    await expect(page.getByRole("main").getByText(plan.greeting, { exact: true })).toBeVisible();
    await expect(page.locator(".prose", { hasText: first.text.split("\n")[0] }).last()).toBeVisible();
    return "我說的和她回的都在";
  });
  await step("傳一張照片", async () => {
    if (first.cost > plan.max_first_cost_usd) {
      throw new Error(`第一則花了 US$${first.cost.toFixed(4)}，第二則可能超過上限，不送`);
    }
    await page.locator('input[type="file"]').setInputFiles({
      name: "red.png", mimeType: "image/png", buffer: Buffer.from(pngUrl(320, 200, RED).split(",")[1], "base64"),
    });
    await expect(page.getByAltText("preview")).toBeVisible();
    const seen = await ask(page, plan.photo_question, plan.max_cost_usd - first.cost);
    await expect(page.getByRole("main").getByAltText("Uploaded")).toBeVisible();
    if (!new RegExp(plan.photo_answer, "i").test(seen.text)) throw new Error(`沒有說對顏色：${seen.text.slice(0, 80)}`);
    return `看得到，US$${seen.cost.toFixed(4)}（兩則合計 US$${(first.cost + seen.cost).toFixed(4)}）`;
  });
  await step("登出測試帳號", async () => {
    await logOut(page);
    return "登出了";
  });
}
