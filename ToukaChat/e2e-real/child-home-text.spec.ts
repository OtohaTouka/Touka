import { expect, test } from "@playwright/test";
import { adminLogin, createChat, createSoul, savedMessages, setChatHome, setSlidingWindow } from "./lib/api";
import { FAKE_MODEL_ID, FAKE_TEXT_REPLY } from "./lib/constants";
import { modelCalls, removeSandboxConfig, resetRecorders, writeSandboxConfig } from "./lib/control";
import { clickChatInList, loginInBrowser, sendMessage, shot } from "./lib/ui";

// 子對話每一輪都帶家對話的原文（ADR-0305），最多模型上限的四分之一：上限設小、家很長，看假模型收到什麼。
// 家自己照舊送全部；家剪短之後放得下，子對話又整段帶，並看得到剪掉那段留下的前情。

const SOUL = "HomeTextSoul";
const HOME = "home-text-home";
const CHILD_TITLE = "旁邊的子對話";
const WINDOWS = "model_context_windows.json";
const SEED_EPOCH_MS = 1_790_000_000_000;
const SEEDED = 20; // 每則約 220 token；上限 8,000 的四分之一放得下八、九則
const OMITTED = /家前面還有 (\d+) 則，原文在家對話/;
const line = (n: number) => `家的第 ${n} 句。`;
const PRELUDE_END = "</soul_prelude>"; // 開頭那個標籤在固定的說明文字裡也有

test.beforeEach(() => {
  // 用預設值設：剪裁讀的型號不在存檔裡，一律照預設的上限
  writeSandboxConfig(WINDOWS, { _default: 8000 });
});

test.afterEach(async () => {
  removeSandboxConfig(WINDOWS);
  await setSlidingWindow(await adminLogin(), { enabled: false });
});

/** 這句話送出去時，模型收到的全部文字。 */
async function sentWith(words: string): Promise<string> {
  const found = (await modelCalls()).filter((call) => call.lastRole === "user" && call.lastText.startsWith(words));
  expect(found).toHaveLength(1);
  return found[0].allText;
}

test("子對話帶的家對話：太長只帶最新的，家自己送全部，剪短後又整段帶", async ({ page }, info) => {
  const admin = await adminLogin();
  await createSoul(admin, SOUL, [], FAKE_MODEL_ID);
  const nodes = Array.from({ length: SEEDED }, (_, n) => [`h${n}`, {
    id: `h${n}`,
    parentId: n ? `h${n - 1}` : null,
    childrenIds: n < SEEDED - 1 ? [`h${n + 1}`] : [],
    role: n % 2 ? "assistant" : "user",
    content: line(n) + "字".repeat(200),
    timestamp: SEED_EPOCH_MS + n,
  }]);
  await createChat(admin, {
    id: HOME, title: "很長的家對話", agentId: SOUL, updatedAt: SEED_EPOCH_MS,
    messages: { currentId: `h${SEEDED - 1}`, messages: Object.fromEntries(nodes) },
  });
  await setChatHome(admin, HOME, SOUL);
  await createChat(admin, { id: "home-text-child", title: CHILD_TITLE, agentId: SOUL, updatedAt: SEED_EPOCH_MS + 1 });
  await loginInBrowser(page);
  await resetRecorders();
  const reply = page.getByText(FAKE_TEXT_REPLY).first();

  await clickChatInList(page, CHILD_TITLE);
  await sendMessage(page, "子對話的第一句");
  await expect(reply).toBeVisible();
  const first = await sentWith("子對話的第一句");
  const omitted = Number(first.match(OMITTED)?.[1]);
  expect(omitted).toBeGreaterThan(SEEDED / 2);
  expect(omitted % 2).toBe(0); // 帶的第一則是使用者那則
  for (let n = 0; n < SEEDED; n++) expect(first.includes(line(n))).toBe(n >= omitted);
  await shot(page, info, "child");

  // 家自己送全部；這一輪結束後，滑動視窗把它剪短
  await setSlidingWindow(admin, { enabled: true, trigger_pct: 30, target_floor_pct: 10, summary_budget_pct: 0, min_keep_pairs: 2 });
  await clickChatInList(page, SOUL); // 家在清單上顯示靈魂的名字
  await expect(page.getByText(line(SEEDED - 1))).toBeVisible();
  await sendMessage(page, "在家裡說的新的一句");
  await expect(reply).toBeVisible();
  const atHome = await sentWith("在家裡說的新的一句");
  expect(atHome).not.toMatch(OMITTED);
  for (let n = 0; n < SEEDED; n++) expect(atHome).toContain(line(n));
  await expect.poll(async () => (await savedMessages(admin, HOME)).length).toBeLessThan(SEEDED / 2);

  // 子對話的下一輪：剪短的家放得下，一則不少（含剛才在家說的），剪掉的那段留下前情
  await clickChatInList(page, CHILD_TITLE);
  await expect(page.getByText("子對話的第一句")).toBeVisible();
  await sendMessage(page, "子對話的第二句");
  await expect(page.getByText(FAKE_TEXT_REPLY)).toHaveCount(2);
  const second = await sentWith("子對話的第二句");
  const left = (await savedMessages(admin, HOME)).map((node) => node.content ?? "");
  expect(second).not.toMatch(OMITTED);
  expect(left).toContain("在家裡說的新的一句");
  for (const content of left) expect(second).toContain(content);
  expect(second).not.toContain(line(0));
  expect(second).toContain(PRELUDE_END);
  expect(first).not.toContain(PRELUDE_END);
  await shot(page, info, "child-after-trim");
});
