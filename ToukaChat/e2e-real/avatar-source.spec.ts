import { expect, test, type Page, type Route } from "@playwright/test";
import { newSoulAccount, PASSWORD, row, seedChats } from "./lib/activity";
import { adminLogin, setChatHome } from "./lib/api";
import { modelCalls } from "./lib/control";
import { WEB_ORIGIN } from "./lib/constants";
import { loginInBrowser, openArtifactsPanel, shot } from "./lib/ui";

// ADR-0351 PR 4：家對話的形象掛在專案上。圖片在沙盒框裡載得出來（blob:null 實證）、點部位送固定句子、
// 只換圖或改程式都會重新掛載、記住的檢視重新整理後還原。
// 形象的兩個端點在這裡攔截回假清單與圖：在專用空間登記專案要隔離執行器清 HOME，沙盒沒有；
// 全域開專用空間會改其他 spec 的保護根。後端端點的行為由 pytest（test_avatar_source_security.py）擋。

const FRAME = 'iframe[title="React Artifact"]';
/** 頁面的 ACTIVATION_WINDOW_MS（5.5 秒）再留一點。 */
const ACTIVATION_WAIT_MS = 6_500;
/** 記住檢視停手一秒才存，再留一點。 */
const VIEW_SAVE_WAIT_MS = 1_800;

const RED_1X1 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4z8AAAAMBAQDJ/pLvAAAAAElFTkSuQmCC";
const BLUE_2X1 = "iVBORw0KGgoAAAANSUhEUgAAAAIAAAABCAIAAAB7QOjdAAAAD0lEQVR4nGNgYPjPwPAfAAUCAf97ThpEAAAAAElFTkSuQmCC";

const entry = (label: string) => `export default function Avatar() {
  const [assets, setAssets] = React.useState({});
  React.useEffect(() => window.toukaChat.onAssets(setAssets), []);
  const view = window.toukaView;
  return (
    <div>
      <span id="text">${label}</span>
      <span id="view">{view ? view.scale + "," + view.x + "," + view.y : "none"}</span>
      <img id="part-hair" alt="hair" src={assets["a.png"]} style={{ width: 40, height: 40 }} onClick={() => window.toukaChat.touch("hair")} />
      <button id="save" onClick={() => window.toukaChat.saveView({ scale: 2, x: 5, y: 6 })}>save</button>
    </div>
  );
}
`;

/** 假的形象來源：版本、入口程式、每張圖（名稱 → 內容 base64）。 */
interface FakeSource { version: string; content: string; images: Record<string, string> }

async function serveAvatar(page: Page, source: () => FakeSource, soul: string): Promise<void> {
  const hashOf = (data: string) => `h-${data.length}-${data.slice(-12)}`;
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
    const data = source().images[url.searchParams.get("name") ?? ""];
    if (!data || hashOf(data) !== url.searchParams.get("hash")) {
      await route.fulfill({ status: 409, json: { detail: { code: "AVATAR_IMAGE_CHANGED" } } });
      return;
    }
    await route.fulfill({ body: Buffer.from(data, "base64"), contentType: "image/png", headers: { "Cache-Control": "no-store" } });
  });
}

const inFrame = (page: Page, id: string) => page.frameLocator(FRAME).locator(`#${id}`);
const touchSwitch = (page: Page) => page.getByRole("switch", { name: "讓點擊送進對話" });
const imageWidth = (page: Page) => inFrame(page, "part-hair").evaluate((img: HTMLImageElement) => img.naturalWidth);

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

    // 1. 形象預設選著；圖在沙盒框裡載得出來（blob:null）
    await expect(inFrame(page, "text")).toHaveText("TEXT_V1", { timeout: 30_000 });
    await expect.poll(() => imageWidth(page)).toBe(1);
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

    // 3. 只換圖：重新載入後框重新掛載、拿到新圖；點擊開關跟著關掉
    source = { ...source, version: "v2", images: { "a.png": BLUE_2X1 } };
    await page.getByRole("button", { name: "重新載入形象" }).click();
    await expect.poll(() => imageWidth(page), { timeout: 20_000 }).toBe(2);
    await expect(touchSwitch(page)).toHaveAttribute("aria-checked", "false");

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
  } finally {
    await context.close();
  }
});
