import { expect, test } from "@playwright/test";
import { adminLogin, createChat, createSoul } from "./lib/api";
import { clickChatInList, loginInBrowser, shot } from "./lib/ui";

// ADR-0364：Touka 重開時被打斷的那一輪由後端合併回對話（generationFailed＋interrupted）。
// 重開時正在跑的步驟標 resultUnknown：寫「結果不明」、不轉圈；還在等核准的標 notRun：寫「沒有執行」，
// 不是一張一直閃、按不了的核准卡。這裡直接存一段合併後的對話（真後端讀回、真前端畫），不必重開後端。
const SOUL = "InterruptedSoul";
const CHAT = "重開時被打斷的一輪";

const node = (id: string, parentId: string | null, childrenIds: string[], rest: object) => ({ id, parentId, childrenIds, ...rest });

test("重開時被打斷的一輪：跑到一半的寫結果不明、等核准的寫沒有執行，都不轉圈也不閃", async ({ page }, info) => {
  const admin = await adminLogin();
  await createSoul(admin, SOUL);
  await createChat(admin, {
    id: "interrupted-turn",
    title: CHAT,
    agentId: SOUL,
    messages: {
      currentId: "a1",
      messages: {
        u1: node("u1", null, ["a1"], { role: "user", content: "幫我發布" }),
        a1: node("a1", "u1", [], {
          role: "assistant",
          content: "先跑測試。",
          generationFailed: true,
          interrupted: true,
          steps: [
            { id: "c1", tool: "read", args: { path: "a.md" }, status: "success", result: "ok", textAt: 5 },
            { id: "c2", tool: "exec", args: { command: "npm publish" }, status: "running", resultUnknown: true, textAt: 5 },
            // 帶上核准資料（execId、倒數）：沒有它的話核准卡本來就不畫，擋不住「沒有執行卻還畫卡」
            {
              id: "c3", tool: "write", args: { path: "b.md" }, status: "awaiting_approval", notRun: true, textAt: 5,
              approval: { execId: "e1", timeout: 300 },
            },
          ],
        }),
      },
    },
  });
  await loginInBrowser(page);
  await clickChatInList(page, CHAT);

  const group = page.getByTestId("tool-group-row");
  await expect(page.getByText("先跑測試。")).toBeVisible();
  // 有狀況的一組自己打開，摘要照實寫
  await expect(group.getByRole("button").first()).toHaveAttribute("aria-expanded", "true");
  await expect(group.getByRole("button").first()).toContainText("1 個沒有執行");
  await expect(group.getByRole("button").first()).toContainText("1 個結果不明");
  await expect(group.getByRole("button").first()).not.toContainText("執行中");
  await expect(group.getByRole("button").first()).not.toContainText("等待審批");

  const unknown = group.getByRole("button", { name: /npm publish/ });
  await expect(unknown).toContainText("結果不明");
  await expect(unknown.locator(".animate-spin")).toHaveCount(0);
  const notRun = group.getByRole("button", { name: /b\.md/ });
  await expect(notRun).toContainText("沒有執行");
  await expect(group.locator(".animate-spin")).toHaveCount(0);
  await expect(group.locator(".animate-pulse")).toHaveCount(0);
  await expect(group.getByText("等待審批")).toHaveCount(0);
  await expect(page.getByRole("button", { name: /批准/ })).toHaveCount(0);
  await shot(page, info, "interrupted", group);
});
