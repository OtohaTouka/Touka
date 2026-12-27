import { expect, test, type Page } from "@playwright/test";
import { adminLogin, createChat, createSoul, disableHooks, savedSnapshot, setChatHome } from "./lib/api";
import { ENV_PASSWORD, MCP_SERVER } from "./lib/constants";
import { removeSandboxSoulFile, sandboxConfigText, sandboxCustomModelText, sandboxSoulText } from "./lib/control";
import { loginInBrowser, openSideMenu, shot } from "./lib/ui";

// 設定檔壞掉時頁面說得出原因、存檔蓋不掉它；MCP 一台寫錯時其他台照常；靈魂與自訂模型的設定壞了可以重建；
// 更新 MCP 不會打開停用的、也不會把舊金鑰交給社群的項目（ADR-0361）。

const CONNECTIONS = "connections.json";
const MCP_CONFIG = "server_config.json";
const MCP_HUB = "mcp_hub.json";
const BROKEN = "e2e-broken";

const before = new Map<string, string>();

test.beforeEach(async ({ page }) => {
  for (const name of [CONNECTIONS, MCP_CONFIG, MCP_HUB]) before.set(name, sandboxConfigText(name));
  await disableHooks(await adminLogin());
  await loginInBrowser(page);
});

test.afterEach(() => {
  for (const [name, text] of before) sandboxConfigText(name, text);
});

async function openPage(page: Page, label: string): Promise<void> {
  await openSideMenu(page);
  await page.getByRole("menuitem", { name: label, exact: true }).click();
}

async function confirmSoulSave(page: Page): Promise<void> {
  await page.getByRole("button", { name: "儲存變更" }).click();
  await page.getByPlaceholder(/管理員密碼/).fill(process.env[ENV_PASSWORD] ?? "");
  await page.getByRole("button", { name: "確認儲存" }).click();
}

async function openSettings(page: Page, ...labels: string[]): Promise<void> {
  await openPage(page, "設定");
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

  await openPage(page, "靈魂核心");
  await page.getByRole("combobox").filter({ hasText: soul }).selectOption(soul);
  const notice = page.getByRole("alert").filter({ hasText: "設定檔內容壞了" });
  await expect(notice).toContainText("重新勾選工具");
  await shot(page, info, "soul-config-broken");

  await page.getByTitle("編輯靈魂").click();
  await page.getByRole("button", { name: "read", exact: true }).click();
  await confirmSoulSave(page);

  await expect(notice).toHaveCount(0);
  const rebuilt = JSON.parse(sandboxSoulText(soul, "config.json")) as { enabled_tools: string[]; is_toukasoul: boolean };
  expect(rebuilt).toMatchObject({ enabled_tools: ["read"], is_toukasoul: true });
  expect(sandboxSoulText(soul, "config.json.bak")).toBe(broken);
});

test("靈魂的設定檔不見：存檔就重建，原本的家對話還是它的", async ({ page }, info) => {
  const soul = "ConfigLostSoul";
  const chat = "config-lost-home";
  const token = await adminLogin();
  await createSoul(token, soul, ["read"]);
  await createChat(token, { id: chat, title: "以前的家", agentId: soul });
  await setChatHome(token, chat, soul);
  removeSandboxSoulFile(soul, "config.json");
  await page.reload();

  await openPage(page, "靈魂核心");
  await page.getByRole("combobox").filter({ hasText: soul }).selectOption(soul);
  const notice = page.getByRole("alert").filter({ hasText: "設定檔不見了" });
  await expect(notice).toContainText("以前的對話會留著");
  await shot(page, info, "soul-config-missing");

  await page.getByTitle("編輯靈魂").click();
  await page.getByRole("button", { name: "read", exact: true }).click();
  await confirmSoulSave(page);

  await expect(notice).toHaveCount(0);
  expect(JSON.parse(sandboxSoulText(soul, "config.json"))).toMatchObject({ enabled_tools: ["read"], is_toukasoul: true });
  expect((await savedSnapshot(token, chat)).session).toMatchObject({ is_home: true, home_for_agent: soul });
});

test("自訂模型：勾得到工具；設定檔壞掉時提醒，存檔就重建、ID 不變", async ({ page }, info) => {
  const model = "e2e_custom";
  const saved = () => JSON.parse(sandboxCustomModelText(model, "config.json")) as { enabled_tools: string[] };
  const save = page.getByRole("button", { name: "Save Config" });
  const read = page.getByRole("button", { name: "read", exact: true });

  await openPage(page, "模型工坊");
  // 還沒有自訂模型時，頁面給的就是一個還沒存的新模型
  const name = page.getByText("模型名稱 (Model Name)").locator("..").getByRole("textbox");
  await expect(name).toHaveValue("新模型");
  await name.fill(model);
  await read.click();
  await expect(read).toHaveAttribute("aria-pressed", "true");
  await shot(page, info, "custom-model-tools");
  await save.click();
  await expect(page.getByText("設定已儲存至伺服器")).toBeVisible();
  expect(saved().enabled_tools).toEqual(["read"]);

  const broken = sandboxCustomModelText(model, "config.json").slice(0, -5);
  sandboxCustomModelText(model, "config.json", broken);
  await page.reload();
  await openPage(page, "模型工坊");
  const notice = page.getByRole("alert").filter({ hasText: "設定檔內容壞了" });
  await expect(notice).toContainText("重新勾選工具");
  await shot(page, info, "custom-model-config-broken");

  await read.click();
  await save.click();
  await expect(notice).toHaveCount(0);
  expect(saved().enabled_tools).toEqual(["read"]);
  expect(sandboxCustomModelText(model, "config.json.bak")).toBe(broken);
});

test("更新 MCP：停用的維持停用；精選的沿用金鑰，社群的要重填", async ({ page }, info) => {
  const recipe = (id: string, name: string, source: string) => ({
    id, name, source, description: name, category: "Dev", command: "uvx", args: ["e2e-nothing==2.0.0"], env_requirements: ["DEMO_KEY"],
  });
  const installed = { command: "uvx", args: ["e2e-nothing==1.0.0"], env: { DEMO_KEY: "old-key" }, enabled: false, disabled_tools: ["drop"] };
  const document = JSON.parse(before.get(MCP_CONFIG)!) as { mcpServers: Record<string, object> };
  Object.assign(document.mcpServers, { "e2e-ours": installed, "e2e-second": installed, "e2e-theirs": installed });
  sandboxConfigText(MCP_CONFIG, JSON.stringify(document));
  // 社群條目自己寫「可以沿用」不算；名稱只差空白與連字號，就是同一個已安裝的鍵
  const hub = [recipe("curated-ours", "E2E Ours", "curated"), recipe("curated-second", "E2E Second", "curated"), { ...recipe("registry-theirs", "E2E Theirs", "registry"), keeps_credentials: true }];
  sandboxConfigText(MCP_HUB, JSON.stringify({ hub }));
  const saved = () => (JSON.parse(sandboxConfigText(MCP_CONFIG)) as typeof document).mcpServers;
  await page.reload();

  await openSettings(page, "代理人能力", "MCP 列表", "探索中心 (Hub)");
  const warning = page.getByRole("note").filter({ hasText: "先前填的金鑰不會沿用" });
  const update = async (name: string) => {
    await page.getByPlaceholder("搜尋 MCP 工具 (名稱、描述)...").fill(name);
    await page.getByRole("button", { name: "更新設定" }).click();
    await expect(page.getByRole("dialog")).toContainText(name);
  };
  const key = page.getByPlaceholder("輸入 DEMO_KEY...");
  const kept = { args: ["e2e-nothing==2.0.0"], enabled: false, disabled_tools: ["drop"] };

  // 填到一半反悔：填過的不能留著，下一個打開的可能是別人的程式
  await update("E2E Ours");
  await key.fill("typed-key");
  await page.getByRole("button", { name: "下次再說" }).click();

  await update("E2E Ours");
  await expect(warning).toHaveCount(0);
  await expect(key).toHaveValue("");
  await page.getByRole("button", { name: "我了解風險，安裝" }).click();
  await expect(page.getByRole("dialog")).toHaveCount(0);
  expect(saved()["e2e-ours"]).toMatchObject({ ...kept, env: { DEMO_KEY: "old-key" } });

  await update("E2E Second");
  await key.fill("typed-key");
  await page.getByRole("button", { name: "我了解風險，安裝" }).click();
  await expect(page.getByRole("dialog")).toHaveCount(0);

  await update("E2E Theirs");
  await expect(warning).toBeVisible();
  await expect(key).toHaveValue("");
  await shot(page, info, "mcp-update-community");
  await page.getByRole("button", { name: "我了解風險，安裝" }).click();
  await expect(page.getByRole("dialog")).toHaveCount(0);
  expect(saved()["e2e-theirs"]).toMatchObject(kept);
  expect(JSON.stringify(saved()["e2e-theirs"])).not.toMatch(/old-key|typed-key/);
});
