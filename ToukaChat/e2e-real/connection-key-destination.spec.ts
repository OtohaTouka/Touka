import { expect, test, type Locator, type Page, type TestInfo } from "@playwright/test";
import fs from "node:fs";
import { adminLogin, disableHooks, refreshModels } from "./lib/api";
import { ENV_PASSWORD, FAKE_MODEL_ORIGIN } from "./lib/constants";
import { sandboxConfigText } from "./lib/control";
import { loginInBrowser, openSideMenu, shot } from "./lib/ui";

// 存好的金鑰只跟著原本的去處：連線換網址、MCP 改名字、匯入設定檔都不會把它帶走，畫面說得出原因；
// 下載備份要重打登入密碼（ADR-0361 決定 14、ADR-0112 D2、ADR-0108 的 2026-12-24 修訂）。
// 網址都是本機的假模型，金鑰都是編的。

const CONNECTIONS = "connections.json";
const MCP_CONFIG = "server_config.json";
const RELAY = "E2E Relay";
const KEYED = "e2e-keyed";
const PLAIN = "e2e-plain";
const NAMES = ["old", "new", "other"];
const [OLD_KEY, NEW_KEY, OTHER_KEY] = NAMES.map((name) => `e2e-${name}-made-up-key`);
const [OLD_URL, NEW_URL, OTHER_URL] = NAMES.map((name) => `${FAKE_MODEL_ORIGIN}/${name}/v1`);

interface StoredConnection {
  id: string;
  name: string;
  url: string;
  apiKey: string | null;
}
type Servers = Record<string, { args?: string[]; env?: Record<string, string> }>;

const before = new Map<string, string>();
let token = "";

const connections = (): StoredConnection[] =>
  JSON.parse(sandboxConfigText(CONNECTIONS)).connections;
const servers = (): Servers => JSON.parse(sandboxConfigText(MCP_CONFIG)).mcpServers;
const relay = () => connections().find((connection) => connection.id === "e2e-relay");

/** 沙盒原本的連線之外，再加一條有金鑰的。 */
function seedRelay(url: string, apiKey: string): string {
  const document = JSON.parse(before.get(CONNECTIONS)!) as { connections: object[] };
  document.connections.push({
    id: "e2e-relay", name: RELAY, url, apiKey,
    provider: "custom", protocol: "openai", enabled: true,
  });
  return sandboxConfigText(CONNECTIONS, JSON.stringify(document));
}

/** 停用的兩台：一台有金鑰、一台沒有。停用的不會真的啟動。 */
function seedServers(): string {
  const document = JSON.parse(before.get(MCP_CONFIG)!) as { mcpServers: Record<string, object> };
  const plain = { command: "uvx", args: ["e2e-nothing==1.0.0"], enabled: false };
  document.mcpServers[KEYED] = { ...plain, env: { DEMO_KEY: OLD_KEY } };
  document.mcpServers[PLAIN] = plain;
  return sandboxConfigText(MCP_CONFIG, JSON.stringify(document));
}

test.beforeEach(async () => {
  for (const name of [CONNECTIONS, MCP_CONFIG]) before.set(name, sandboxConfigText(name));
  token = await adminLogin();
  await disableHooks(token);
});

test.afterEach(async () => {
  for (const [name, text] of before) sandboxConfigText(name, text);
  await refreshModels(token); // 後面的測試不能再看到這裡加的連線
});

async function openSettings(page: Page, ...labels: string[]): Promise<void> {
  await openSideMenu(page);
  await page.getByRole("menuitem", { name: "設定", exact: true }).click();
  for (const label of labels) await page.getByText(label, { exact: true }).first().click();
}

/** 深色、淺色各一張；換主題不重新載入，填到一半的內容還在。頁面不能橫向捲動。 */
async function lookAt(page: Page, info: TestInfo, step: string, focus?: Locator): Promise<void> {
  for (const theme of ["dark", "light"]) {
    await page.evaluate((newValue) => window.dispatchEvent(
      new StorageEvent("storage", { key: "touka_theme_mode", newValue })), theme);
    await expect(page.locator("html")).toHaveClass(new RegExp(`(^| )${theme}( |$)`));
    await shot(page, info, `${step}-${theme}`, focus);
  }
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  expect(overflow).toBeLessThanOrEqual(0);
}

const field = (page: Page, label: string) =>
  page.getByText(label, { exact: true }).locator("..").getByRole("textbox");
const keyField = (page: Page) => page.getByPlaceholder("sk-...");
const keyNeeded = (page: Page) =>
  page.getByRole("note").filter({ hasText: "網址換了，原本的金鑰不會跟過去" });

async function editRelay(page: Page, ...labels: string[]): Promise<Locator> {
  await openSettings(page, ...labels, "連接端點");
  await page.getByRole("button", { name: `編輯連線 ${RELAY}` }).click();
  await expect(page.getByText(`編輯中：${RELAY}`)).toBeVisible();
  return field(page, "端點 URL");
}

test("連線改網址：金鑰欄自己打開；重填用新的，留空就存成沒有金鑰並提醒", async ({ page }, info) => {
  seedRelay(OLD_URL, OLD_KEY);
  await loginInBrowser(page);
  const url = await editRelay(page, "模型與供應商");
  const save = page.getByRole("button", { name: "儲存變更" });
  await expect(url).toHaveValue(OLD_URL);
  await expect(keyField(page)).toHaveCount(0);

  await url.fill(NEW_URL);
  await expect(keyNeeded(page)).toBeVisible();
  await expect(keyField(page)).toBeVisible();
  await lookAt(page, info, "key-needed", save);
  for (const same of [OLD_URL, `${OLD_URL}/`]) { // 改回來、只差結尾斜線：照舊
    await url.fill(NEW_URL);
    await url.fill(same);
    await expect(keyNeeded(page)).toHaveCount(0);
    await expect(keyField(page)).toHaveCount(0);
  }

  await url.fill(NEW_URL);
  await keyField(page).fill(NEW_KEY);
  await save.click();
  await expect(page.getByText("連線已儲存")).toBeVisible();
  await expect(page.getByText(`編輯中：${RELAY}`)).toHaveCount(0);
  expect(relay()).toMatchObject({ url: NEW_URL, apiKey: NEW_KEY });
  const others = connections().filter(({ id }) => id !== "e2e-relay");
  expect(others).toMatchObject(JSON.parse(before.get(CONNECTIONS)!).connections);

  await page.getByRole("button", { name: `編輯連線 ${RELAY}` }).click();
  await url.fill(OTHER_URL);
  await save.click();
  await expect(page.getByText(`已存檔，但這些連線沒有金鑰：${RELAY}。`)).toBeVisible();
  await shot(page, info, "saved-without-key");
  expect(relay()).toMatchObject({ url: OTHER_URL });
  expect(relay()?.apiKey).toBeFalsy();
});

test("別處已經換了網址，這一頁是舊清單：存檔被拒並說出名稱，檔案不變", async ({ page }, info) => {
  seedRelay(OLD_URL, OLD_KEY);
  await loginInBrowser(page);
  await editRelay(page, "模型與供應商");
  const elsewhere = seedRelay(OTHER_URL, OTHER_KEY);

  const timeout = page.getByRole("spinbutton");
  await timeout.fill("30");
  await page.getByRole("button", { name: "儲存變更" }).click();
  await expect(page.getByText(`「${RELAY}」的網址、名稱或程式和原本的不同`)).toBeVisible();
  await shot(page, info, "refused");
  expect(sandboxConfigText(CONNECTIONS)).toBe(elsewhere);
  await expect(timeout).toHaveValue("30");
  await expect(page.locator("body")).not.toContainText(OTHER_KEY);
});

test("MCP 改名字：先提醒圓點要換成真的金鑰；沒換就不存，換了才存", async ({ page }, info) => {
  const seeded = seedServers();
  await loginInBrowser(page);
  await openSettings(page, "代理人能力", "MCP 列表");
  await page.getByRole("button", { name: `編輯 MCP 伺服器 ${KEYED}` }).click();
  const hint = page.getByRole("note").filter({ hasText: "顯示成圓點的金鑰不會跟過去" });
  await expect(page.getByText(`正在編輯: ${KEYED}`)).toBeVisible();
  await expect(hint).toHaveCount(0);

  await page.getByPlaceholder("例如: memory").fill("e2e-renamed");
  await expect(hint).toBeVisible();
  await lookAt(page, info, "mcp-keys-needed", hint);
  const finish = async () => {
    const confirm = page.getByRole("button", { name: "確認", exact: true });
    await page.getByRole("button", { name: "完成編輯" }).click();
    await confirm.click();
    await expect(confirm).toHaveCount(0); // 退場動畫中再跳一個，畫面上會有兩顆
  };
  await finish();
  await expect(page.getByText("「e2e-renamed」的網址、名稱或程式和原本的不同")).toBeVisible();
  await shot(page, info, "mcp-refused");
  expect(sandboxConfigText(MCP_CONFIG)).toBe(seeded);

  await page.getByPlaceholder(/"API_KEY"/).fill(JSON.stringify({ DEMO_KEY: NEW_KEY }));
  await expect(hint).toHaveCount(0);
  await finish();
  await expect.poll(() => servers()["e2e-renamed"]?.env).toEqual({ DEMO_KEY: NEW_KEY });
  expect(servers()[KEYED]).toBeUndefined();
});

test("匯出檔沒有金鑰；匯入時會換去處的那一筆不動、畫面列出來，別筆照常", async ({ page }, info) => {
  seedRelay(OLD_URL, OLD_KEY);
  seedServers();
  await loginInBrowser(page);
  await openSettings(page, "系統管理", "系統備份");
  const [exported] = await Promise.all([
    page.waitForEvent("download"),
    page.getByRole("button", { name: "匯出", exact: true }).click(),
  ]);
  const text = fs.readFileSync(await exported.path(), "utf8");
  expect(text).not.toContain(OLD_KEY);

  // 只留這兩區；指紋對不上會被拒收，所以連 manifest 一起拿掉
  const { export_kind, schema_version, sections } = JSON.parse(text);
  const [links, mcp] = [sections.connections, sections.mcp_servers];
  links.data.connections.find(({ id }: StoredConnection) => id === "e2e-relay").url = NEW_URL;
  for (const name of [KEYED, PLAIN]) mcp.data.mcpServers[name].args = ["e2e-nothing==2.0.0"];
  const kinds = { connections: links, mcp_servers: mcp };
  const snapshot = JSON.stringify({ export_kind, schema_version, sections: kinds });
  await page.locator('input[type="file"]').setInputFiles({
    name: "touka-settings.json", mimeType: "application/json", buffer: Buffer.from(snapshot),
  });

  const kept = page.getByRole("listitem").filter({ hasText: "這一筆維持本機現在的設定" });
  await expect(kept).toHaveCount(2);
  await expect(kept.filter({ hasText: `connection:${RELAY}` })).toBeVisible();
  await expect(kept.filter({ hasText: `mcp:${KEYED}` })).toBeVisible();
  await lookAt(page, info, "import-preview", kept.last());

  await page.getByRole("button", { name: "套用設定" }).click();
  await page.getByPlaceholder("你的帳號密碼").fill(process.env[ENV_PASSWORD] ?? "");
  await page.getByRole("button", { name: "確認套用" }).click();
  // 套用前會先做一份系統備份
  await expect(page.getByText("設定快照已套用")).toBeVisible({ timeout: 90_000 });
  await expect(kept).toHaveCount(2);
  expect(relay()).toMatchObject({ url: OLD_URL, apiKey: OLD_KEY });
  expect(servers()[KEYED])
    .toMatchObject({ args: ["e2e-nothing==1.0.0"], env: { DEMO_KEY: OLD_KEY } });
  expect(servers()[PLAIN]).toMatchObject({ args: ["e2e-nothing==2.0.0"] });
});

test("下載備份：登入密碼打錯不給、密語不用重打；打對才下載", async ({ page }, info) => {
  await loginInBrowser(page);
  await openSettings(page, "系統管理", "系統備份");
  await page.getByRole("button", { name: "立即建立備份" }).click();
  await expect(page.getByText("備份成功完成！")).toBeVisible({ timeout: 90_000 });

  await page.getByRole("button", { name: /^下載備份 / }).first().click();
  const dialog = page.getByRole("dialog");
  const passphrase = dialog.getByLabel("加密密碼短語");
  const login = dialog.getByLabel("你的登入密碼");
  const download = dialog.getByRole("button", { name: "加密並下載" });
  await passphrase.fill("e2e-long-passphrase");
  await expect(download).toBeDisabled();

  await login.fill("not-the-password");
  await download.click();
  await expect(page.getByText("密碼二次驗證失敗")).toBeVisible();
  await expect(login).toHaveValue("");
  await expect(passphrase).toHaveValue("e2e-long-passphrase");
  await lookAt(page, info, "wrong-password");

  await login.fill(process.env[ENV_PASSWORD] ?? "");
  const [file] = await Promise.all([page.waitForEvent("download"), download.click()]);
  await expect(dialog).toHaveCount(0);
  expect(file.suggestedFilename()).toMatch(/_encrypted\.zip$/);
  expect(fs.readFileSync(await file.path()).subarray(0, 2).toString()).toBe("PK");
});

test.describe("手機", () => {
  test.use({ viewport: { width: 375, height: 812 } });

  test("手機：改網址時說明看得完、不橫向捲動", async ({ page }, info) => {
    seedRelay(OLD_URL, OLD_KEY);
    await loginInBrowser(page);
    const url = await editRelay(page); // 手機上分頁排成一列，沒有分組
    await url.fill(NEW_URL);
    await expect(keyNeeded(page)).toBeVisible();
    await lookAt(page, info, "key-needed", keyNeeded(page));
  });
});
