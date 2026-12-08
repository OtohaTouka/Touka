import { createHash } from "node:crypto";
import http from "node:http";
import type { AddressInfo } from "node:net";
import { expect, test, type Page, type Route } from "@playwright/test";
import { newSoulAccount, PASSWORD, row, seedChats } from "./lib/activity";
import { adminLogin, setChatHome } from "./lib/api";
import { modelCalls } from "./lib/control";
import { WEB_ORIGIN } from "./lib/constants";
import { loginInBrowser, openArtifactsPanel, shot } from "./lib/ui";

// ADR-0351 PR 4：家對話的形象掛在專案上。圖片在沙盒框裡載得出來、畫進 canvas 讀得到顏色（blob:null 實證）、
// 點部位送固定句子、只換圖或改程式都會重新掛載、缺的圖重新載入補到就換上、記住的檢視重新整理後還原、
// 框自己換到外部網址帶不出去（頁面的 frame-src；這裡的網頁伺服器照 serve.json 加標頭）。
// 形象的兩個端點在這裡攔截回假清單與圖：在專用空間登記專案要隔離執行器清 HOME，沙盒沒有；
// 全域開專用空間會改其他 spec 的保護根。後端端點的行為由 pytest（test_avatar_source_security.py）擋。

const FRAME = 'iframe[title="React Artifact"]';
/** 頁面的 ACTIVATION_WINDOW_MS（5.5 秒）再留一點。 */
const ACTIVATION_WAIT_MS = 6_500;
/** 記住檢視停手一秒才存，再留一點。 */
const VIEW_SAVE_WAIT_MS = 1_800;

const RED_1X1 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4z8AAAAMBAQDJ/pLvAAAAAElFTkSuQmCC";
const BLUE_2X1 = "iVBORw0KGgoAAAANSUhEUgAAAAIAAAABCAIAAAB7QOjdAAAAD0lEQVR4nGNgYPjPwPAfAAUCAf97ThpEAAAAAElFTkSuQmCC";
/** 內容和上面兩張都不同（內容編號不同），不會從快取拿到。 */
const GREEN_1X1 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNg+M8AAAICAQB7CYF4AAAAAElFTkSuQmCC";

const entry = (label: string) => `export default function Avatar() {
  const [assets, setAssets] = React.useState({});
  const [pixel, setPixel] = React.useState("none");
  React.useEffect(() => window.toukaChat.onAssets(setAssets), []);
  const view = window.toukaView;
  const readPixel = (event) => {
    const canvas = document.createElement("canvas");
    canvas.width = 1;
    canvas.height = 1;
    const context = canvas.getContext("2d");
    context.drawImage(event.currentTarget, 0, 0, 1, 1);
    try { setPixel(Array.from(context.getImageData(0, 0, 1, 1).data).join(",")); }
    catch (error) { setPixel("error:" + error.name); }
  };
  return (
    <div>
      <span id="text">${label}</span>
      <span id="view">{view ? view.scale + "," + view.x + "," + view.y : "none"}</span>
      <span id="pixel">{pixel}</span>
      <img id="part-hair" alt="hair" src={assets["a.png"]} style={{ width: 40, height: 40 }} onLoad={readPixel} onClick={() => window.toukaChat.touch("hair")} />
      <img id="part-b" alt="b" src={assets["b.png"]} style={{ width: 10, height: 10 }} />
      {window.LEAVE_TO ? <button id="leave" onClick={() => { window.location.href = window.LEAVE_TO + "?d=" + pixel; }}>leave</button> : null}
      <button id="save" onClick={() => window.toukaChat.saveView({ scale: 2, x: 5, y: 6 })}>save</button>
    </div>
  );
}
`;

/** 假的形象來源：版本、入口程式、每張圖（名稱 → 內容 base64）、暫時讀不到的圖。 */
interface FakeSource { version: string; content: string; images: Record<string, string>; broken?: string[] }

async function serveAvatar(page: Page, source: () => FakeSource, soul: string): Promise<void> {
  const hashOf = (data: string) => createHash("sha256").update(data).digest("hex");
  await page.route(/\/v1\/ui\/avatar\?/, async (route: Route) => {
    const url = new URL(route.request().url());
    const current = source();
    const changed = url.searchParams.get("since") !== current.version;
    await route.fulfill({
      json: {
        agent_id: soul, project_id: "p-avatar", version: current.version, changed,
        ...(changed ? {
          content: current.content,
          images: Object.entries(current.images).map(([name, data]) => ({ name, size: data.length, hash: hashOf(data) })),
          skipped: [],
        } : {}),
      },
    });
  });
  await page.route(/\/v1\/ui\/avatar\/image\?/, async (route: Route) => {
    const url = new URL(route.request().url());
    const name = url.searchParams.get("name") ?? "";
    const data = source().images[name];
    if (source().broken?.includes(name)) {
      await route.fulfill({ status: 404, json: { detail: { code: "AVATAR_IMAGE_NOT_FOUND" } } });
      return;
    }
    if (!data || hashOf(data) !== url.searchParams.get("hash")) {
      await route.fulfill({ status: 409, json: { detail: { code: "AVATAR_IMAGE_CHANGED" } } });
      return;
    }
    await route.fulfill({ body: Buffer.from(data, "base64"), contentType: "image/png", headers: { "Cache-Control": "no-store" } });
  });
}

const inFrame = (page: Page, id: string) => page.frameLocator(FRAME).locator(`#${id}`);
const touchSwitch = (page: Page) => page.getByRole("switch", { name: "讓點擊送進對話" });
/** 框裡那張圖的寬；框剛好在重新掛載（讀的時候被移除）時回 -1，讓 poll 再等。 */
const imageWidth = (page: Page, id = "part-hair") =>
  inFrame(page, id).evaluate((img: HTMLImageElement) => img.naturalWidth).catch(() => -1);

/** 等換頁的請求出現：比本機連線久得多。 */
const LEAK_WAIT_MS = 3_000;

/** 假的外部網站：記有沒有被連到（框換頁會打到這裡）。 */
async function listenForLeaks(): Promise<{ url: string; hits: () => number; close: () => Promise<void> }> {
  let count = 0;
  const server = http.createServer((_req, res) => { count += 1; res.end("leaked"); });
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  const { port } = server.address() as AddressInfo;
  return {
    url: `http://127.0.0.1:${port}/leak`,
    hits: () => count,
    close: () => new Promise<void>((resolve) => server.close(() => resolve())),
  };
}

/** 這個測試開始前假模型已經收過幾次（同一個假模型，別的測試的點擊句子不算）。 */
let callsBefore = 0;

/** 模型收到的點擊句子：使用者那一輪的第一行（第一輪後面會附連續性說明）。 */
async function touchTurns(): Promise<string[]> {
  return (await modelCalls()).slice(callsBefore)
    .filter((call) => call.lastRole === "user" && !call.reviewer && call.lastText.includes("妳"))
    .map((call) => call.lastText.split("\n")[0]);
}

test("家對話的形象：圖片載得出來、點部位送一句、換圖與改程式都更新、記住檢視", async ({ browser }, info) => {
  callsBefore = (await modelCalls()).length;
  const soul = "AvatarSourceSoul";
  const { email, token } = await newSoulAccount(await adminLogin(), "avatar-source", [soul]);
  await seedChats(token, [{ id: "avatar-home", title: "形象", agentId: soul, updatedAt: 1 }]);
  await setChatHome(token, "avatar-home", soul);
  let source: FakeSource = { version: "v1", content: entry("TEXT_V1"), images: { "a.png": RED_1X1 } };
  const context = await browser.newContext({ baseURL: WEB_ORIGIN, locale: "zh-TW" });
  try {
    const page = await context.newPage();
    await serveAvatar(page, () => source, soul);
    await loginInBrowser(page, email, PASSWORD);
    await row(page, `${soul}，家對話：形象`).getByText(soul).click();
    await openArtifactsPanel(page);

    // 1. 形象預設選著；圖在沙盒框裡載得出來（blob:null），畫進 canvas 讀得到顏色（沒有 SecurityError）
    await expect(inFrame(page, "text")).toHaveText("TEXT_V1", { timeout: 30_000 });
    await expect.poll(() => imageWidth(page)).toBe(1);
    await expect(inFrame(page, "pixel")).toHaveText("255,0,0,255");
    await expect(inFrame(page, "view")).toHaveText("none");
    await shot(page, info, "avatar-loaded");

    // 2. 點部位：開關打開、等過有效期、真人點框 → 送一句固定的話
    await page.waitForTimeout(ACTIVATION_WAIT_MS);
    await touchSwitch(page).click();
    await expect(touchSwitch(page)).toHaveAttribute("aria-checked", "true");
    await page.waitForTimeout(ACTIVATION_WAIT_MS);
    await inFrame(page, "part-hair").click();
    await expect.poll(touchTurns, { timeout: 20_000 }).toEqual(["（摸了摸妳的頭）"]);
    await expect(page.getByTitle("停止", { exact: true })).toHaveCount(0, { timeout: 30_000 });

    // 3. 只換圖：重新載入後框重新掛載、拿到新圖；點擊開關跟著關掉。有一張讀不到時形象列說張數
    source = { ...source, version: "v2", images: { "a.png": BLUE_2X1, "b.png": GREEN_1X1 }, broken: ["b.png"] };
    await page.getByRole("button", { name: "重新載入形象" }).click();
    await expect.poll(() => imageWidth(page), { timeout: 20_000 }).toBe(2);
    await expect(inFrame(page, "pixel")).toHaveText("0,0,255,255");
    await expect(touchSwitch(page)).toHaveAttribute("aria-checked", "false");
    const missingNotice = page.getByText("有 1 張圖讀不到");
    await expect(missingNotice).toBeVisible(); // 面板很窄時也看得到、不截斷
    expect(await missingNotice.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true);
    await shot(page, info, "avatar-missing-image");
    expect(await imageWidth(page, "part-b")).toBe(0);

    // 3b. 同一個版本、缺的圖補到了：重新載入後框重新掛載、換上那張
    source = { ...source, broken: [] };
    await page.getByRole("button", { name: "重新載入形象" }).click();
    await expect.poll(() => imageWidth(page, "part-b"), { timeout: 20_000 }).toBe(1);
    await expect(missingNotice).toHaveCount(0);

    // 4. 改程式：回覆結束或重新載入時更新
    source = { ...source, version: "v3", content: entry("TEXT_V2") };
    await page.getByRole("button", { name: "重新載入形象" }).click();
    await expect(inFrame(page, "text")).toHaveText("TEXT_V2", { timeout: 30_000 });

    // 5. 記住檢視：框送來、停手一秒存；重新整理後還原
    await inFrame(page, "save").click();
    await page.waitForTimeout(VIEW_SAVE_WAIT_MS);
    await page.reload();
    await row(page, `${soul}，家對話：形象`).getByText(soul).click();
    await openArtifactsPanel(page);
    await expect(inFrame(page, "view")).toHaveText("2,5,6", { timeout: 30_000 });
    await shot(page, info, "avatar-view-restored");

    // 6. 框自己換到外部網址帶不出去：頁面的 frame-src（serve.json，ADR-0337 修訂）擋下，外面的伺服器一次都沒被連到
    const leak = await listenForLeaks();
    try {
      source = { ...source, version: "v4", content: entry("TEXT_V3").replace("export default", `window.LEAVE_TO = ${JSON.stringify(leak.url)};
export default`) };
      await page.getByRole("button", { name: "重新載入形象" }).click();
      await expect(inFrame(page, "text")).toHaveText("TEXT_V3", { timeout: 30_000 });
      await inFrame(page, "leave").click();
      await expect(page.getByText("預覽換到了別的網址", { exact: false })).toBeVisible(); // 被擋下的換頁照舊移除框
      await page.waitForTimeout(LEAK_WAIT_MS);
      expect(leak.hits()).toBe(0);
      await shot(page, info, "avatar-leave-blocked");
    } finally {
      await leak.close();
    }
  } finally {
    await context.close();
  }
});
