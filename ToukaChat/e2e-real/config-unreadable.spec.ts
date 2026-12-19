import { expect, test, type Page } from "@playwright/test";
import { adminLogin, createSoul, disableHooks } from "./lib/api";
import { ENV_PASSWORD, MCP_SERVER } from "./lib/constants";
import { sandboxConfigText, sandboxSoulText } from "./lib/control";
import { loginInBrowser, openSideMenu, shot } from "./lib/ui";

// 設定檔壞掉時頁面說得出原因、存檔蓋不掉它；MCP 一台寫錯時其他台照常；靈魂的設定壞了可以重建（ADR-0361）。

const CONNECTIONS = "connections.json";
const MCP_CONFIG = "server_config.json";
const BROKEN = "e2e-broken";

const before = new Map<string, string>();

test.beforeEach(async ({ page }) => {
  for (const name of [CONNECTIONS, MCP_CONFIG]) before.set(name, sandboxConfigText(name));
  await disableHooks(await adminLogin());
  await loginInBrowser(page);
});

test.afterEach(() => {
  for (const [name, text] of before) sandboxConfigText(name, text);
});

async function openSettings(page: Page, ...labels: string[]): Promise<void> {
  await openSideMenu(page);
  await page.getByRole("menuitem", { name: "設定", exact: true }).click();
  for (const label of labels) await page.getByText(label, { exact: true }).first().click();
}

test("連線設定壞掉：說出哪個檔、哪裡，存不了也蓋不掉；修好後重讀就能用", async ({ page }, info) => {
  const good = before.get(CONNECTIONS)!;
  const broken = good.slice(0, good.length - 5);
  // 先正常開一次：瀏覽器記得清單，弄壞之後畫面上還有東西可以按，正是最容易蓋掉原檔的情況
  await openSettings(page, "模型與供應商", "連接端點");
  await expect(page.getByRole("checkbox").first()).toBeVisible();
  sandboxConfigText(CONNECTIONS, broken);
  await page.reload();

  await openSettings(page, "模型與供應商", "連接端點");
  const notice = page.getByRole("alert").filter({ hasText: CONNECTIONS });
  await expect(notice).toContainText("內容讀不懂");
  await expect(notice).toContainText("line");
  await shot(page, info, "connections-broken");

  await page.getByRole("checkbox").first().click();
  await expect(page.getByText(/讀不懂/)).toHaveCount(2); // 頁面上的說明，加上這次存檔被擋下的提示
  expect(sandboxConfigText(CONNECTIONS)).toBe(broken);

  sandboxConfigText(CONNECTIONS, good);
  await notice.getByRole("button", { name: "重新讀取" }).click();
  await expect(notice).toHaveCount(0);
});

test("MCP 一台寫錯：列出來、其他照常；存別台時還在，按刪除才刪", async ({ page }, info) => {
  const document = JSON.parse(before.get(MCP_CONFIG)!) as { mcpServers: Record<string, object> };
  const wrong = { command: "npx", args: ["e2e-nothing"], type: "stdio", enabled: false };
  document.mcpServers[BROKEN] = wrong;
  sandboxConfigText(MCP_CONFIG, JSON.stringify(document));
  const saved = () => (JSON.parse(sandboxConfigText(MCP_CONFIG)) as typeof document).mcpServers;

  await openSettings(page, "代理人能力", "MCP 列表");
  const section = page.getByRole("region", { name: "設定頁看不懂的伺服器" });
  await expect(section).toContainText(BROKEN);
  await expect(section).toContainText("type");
  await expect(page.getByText(MCP_SERVER, { exact: true }).first()).toBeVisible();
  await shot(page, info, "mcp-one-broken");

  const toggle = page.getByRole("button", { name: "停用", exact: true }).first();
  await toggle.click();
  await expect.poll(() => (saved()[MCP_SERVER] as { enabled?: boolean }).enabled).toBe(false);
  expect(saved()[BROKEN]).toEqual(wrong);
  await page.getByRole("button", { name: "啟用", exact: true }).first().click();
  await expect.poll(() => (saved()[MCP_SERVER] as { enabled?: boolean }).enabled).toBe(true);

  await section.getByRole("button", { name: `刪除「${BROKEN}」` }).click();
  await page.getByRole("button", { name: "確認移除" }).click();
  await expect(section).toHaveCount(0);
  expect(Object.keys(saved())).toEqual(Object.keys(document.mcpServers).filter((name) => name !== BROKEN));
});

test("靈魂的設定檔壞掉：頁面提醒，重新勾選工具後存檔就重建，壞檔留一份", async ({ page }, info) => {
  const soul = "ConfigRepairSoul";
  await createSoul(await adminLogin(), soul, ["read"]);
  const broken = sandboxSoulText(soul, "config.json").slice(0, -5);
  sandboxSoulText(soul, "config.json", broken);
  await page.reload();

  await openSideMenu(page);
  await page.getByRole("menuitem", { name: "靈魂核心", exact: true }).click();
  await page.getByRole("combobox").filter({ hasText: soul }).selectOption(soul);
  const notice = page.getByRole("alert").filter({ hasText: "設定檔內容壞了" });
  await expect(notice).toContainText("重新勾選工具");
  await shot(page, info, "soul-config-broken");

  await page.getByTitle("編輯靈魂").click();
  await page.getByRole("button", { name: "read", exact: true }).click();
  await page.getByRole("button", { name: "儲存變更" }).click();
  await page.getByPlaceholder(/管理員密碼/).fill(process.env[ENV_PASSWORD] ?? "");
  await page.getByRole("button", { name: "確認儲存" }).click();

  await expect(notice).toHaveCount(0);
  const rebuilt = JSON.parse(sandboxSoulText(soul, "config.json")) as { enabled_tools: string[]; is_toukasoul: boolean };
  expect(rebuilt).toMatchObject({ enabled_tools: ["read"], is_toukasoul: true });
  expect(sandboxSoulText(soul, "config.json.bak")).toBe(broken);
});
