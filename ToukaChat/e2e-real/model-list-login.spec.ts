import { expect, test, type APIRequestContext, type Page, type Request } from "@playwright/test";
import { logOut, newSoulAccount, PASSWORD } from "./lib/activity";
import { adminLogin } from "./lib/api";
import { API_ORIGIN, FAKE_MODEL_ID, FAKE_TEXT_REPLY, WEB_ORIGIN } from "./lib/constants";
import { composer, loginInBrowser, newChatWith, selectSoul, sendMessage, shot, submitLogin, waitForModelPicker } from "./lib/ui";

// 模型清單留著給外部工具讀，但沒登入的人看不到靈魂、自訂模型與連線帶來的模型叫什麼（ADR-0034 修訂）。
// 畫面登入後、重新整理後、換帳號後、登入卡失效後，選單都要和以前一樣完整，選好的靈魂也不能變。
const LIST_URL = `${API_ORIGIN}/v1/models`;
const CUSTOM_MODEL = "e2e_list_custom";

const isListRead = (request: Request) => request.method() === "GET" && request.url() === LIST_URL;
const picker = (page: Page) => page.getByRole("combobox", { name: "選擇模型" });

/** 選單裡看得到這些名字；看完關起來。 */
async function expectOffered(page: Page, names: string[]): Promise<void> {
  await picker(page).click();
  for (const name of names) await expect(page.getByRole("option", { name })).toBeVisible();
  await page.keyboard.press("Escape");
}

/** 記下這一頁每次讀清單有沒有帶登入卡。 */
function listReads(page: Page): boolean[] {
  const withCard: boolean[] = [];
  page.on("request", (request) => {
    if (isListRead(request)) withCard.push("authorization" in request.headers());
  });
  return withCard;
}

async function saveCustomModel(request: APIRequestContext, token: string): Promise<void> {
  const saved = await request.post(`${API_ORIGIN}/v1/ui/custom_models/${CUSTOM_MODEL}`, {
    headers: { authorization: `Bearer ${token}`, origin: WEB_ORIGIN },
    data: { name: CUSTOM_MODEL, config: { base_model: FAKE_MODEL_ID }, systemPrompt: "實際驗證用" },
  });
  expect(saved.ok(), await saved.text()).toBe(true);
}

test("沒登入看不到名字；登入、重新整理、換帳號，靈魂都在、選的沒變", async ({ page, request }, info) => {
  const admin = await adminLogin();
  const first = await newSoulAccount(admin, "list-first", ["ListFirstSoul"]);
  const second = await newSoulAccount(admin, "list-second", ["ListSecondSoul"]);
  await saveCustomModel(request, admin);
  const names = ["ListFirstSoul", "ListSecondSoul", CUSTOM_MODEL, FAKE_MODEL_ID];
  const reads = listReads(page);

  // 登入頁：畫面自己不讀；從這一頁直接打，三個入口都沒有名字
  await page.goto("/login");
  await page.getByPlaceholder("Password").waitFor();
  await page.waitForLoadState("networkidle");
  expect(reads).toEqual([]);
  const seen = await page.evaluate(async (base) => {
    const paths = ["", "/search?q=e", "/ToukaSoulListFirstSoul", "/ToukaSoulNobodyHere"];
    // eslint-disable-next-line no-restricted-globals -- 就是要沒有登入卡、不經前端的 fetchTouka
    const replies = await Promise.all(paths.map((path) => fetch(base + path)));
    return Promise.all(replies.map(async (reply) => ({ status: reply.status, text: await reply.text() })));
  }, LIST_URL);
  expect(seen.map((reply) => reply.status)).toEqual([200, 200, 200, 200]);
  for (const name of names) expect(seen[0].text + seen[1].text).not.toContain(name);
  // 問真的有的靈魂和問沒有的，差別只有問的那個名字（舊前綴不會被糾正成正式名稱）
  expect(seen[2].text.replaceAll("ListFirstSoul", "NobodyHere")).toBe(seen[3].text);
  await shot(page, info, "login-page");

  reads.length = 0;
  await submitLogin(page, first.email, PASSWORD);
  await waitForModelPicker(page);
  await expectOffered(page, names);
  await newChatWith(page, "ListFirstSoul");
  await sendMessage(page, "清單登入後的一則");
  await expect(page.getByText(FAKE_TEXT_REPLY).first()).toBeVisible();

  await page.reload();
  await composer(page).waitFor();
  await expect(picker(page)).toContainText("ListFirstSoul");
  await expectOffered(page, names);
  await expect(picker(page)).toContainText("ListFirstSoul");
  await shot(page, info, "after-reload");

  await logOut(page);
  await submitLogin(page, second.email, PASSWORD);
  await waitForModelPicker(page);
  // 登出時整個聊天畫面都卸下了：重新選預設模型，不留上一個人選的靈魂
  await expect(picker(page)).not.toContainText("ListFirstSoul");
  await expectOffered(page, names);
  await newChatWith(page, "ListSecondSoul");
  await sendMessage(page, "換帳號之後的一則");
  await expect(page.getByText(FAKE_TEXT_REPLY).first()).toBeVisible();
  await shot(page, info, "second-account");

  // 畫面每次讀清單都帶著登入卡：沒有哪一次會拿到少的清單
  expect(reads.length).toBeGreaterThanOrEqual(3);
  expect(reads).not.toContain(false);

  await request.delete(`${API_ORIGIN}/v1/ui/custom_models/${CUSTOM_MODEL}`, {
    headers: { authorization: `Bearer ${admin}`, origin: WEB_ORIGIN },
  });
});

test("登入卡失效時會自動續期重讀，靈魂不會不見", async ({ page, playwright }, info) => {
  const { email } = await newSoulAccount(await adminLogin(), "list-stale", ["ListStaleSoul"]);
  await loginInBrowser(page, email, PASSWORD);
  await newChatWith(page, "ListStaleSoul");
  await sendMessage(page, "卡失效之前的一則");
  await expect(page.getByText(FAKE_TEXT_REPLY).first()).toBeVisible();

  // 真的失效的卡：另外登入一處，再登出那一處
  const elsewhere = await playwright.request.newContext();
  const loggedIn = await elsewhere.post(`${API_ORIGIN}/v1/auth/login`, { data: { email, password: PASSWORD } });
  const authorization = `Bearer ${((await loggedIn.json()) as { access_token: string }).access_token}`;
  expect((await elsewhere.get(LIST_URL, { headers: { authorization } })).status()).toBe(200);
  await elsewhere.post(`${API_ORIGIN}/v1/auth/logout`);
  await elsewhere.dispose();

  // 重新整理後第一次讀清單用那張失效的卡送出：後端回 401，前端續期再讀一次
  let swapped = false;
  await page.route((url) => url.href === LIST_URL, async (route) => {
    const headers = route.request().headers();
    if (swapped || !headers.authorization) return route.fallback();
    swapped = true;
    return route.continue({ headers: { ...headers, authorization } });
  });
  const statuses: number[] = [];
  page.on("response", (response) => {
    if (isListRead(response.request())) statuses.push(response.status());
  });

  await page.reload();
  await composer(page).waitFor();
  await expect(picker(page)).toContainText("ListStaleSoul");
  await expectOffered(page, ["ListStaleSoul", FAKE_MODEL_ID]);
  expect(statuses).toContain(401);
  expect(statuses.at(-1)).toBe(200);
  await selectSoul(page, "ListStaleSoul");
  await shot(page, info, "after-renewal");
});
