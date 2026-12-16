import { expect, test } from "@playwright/test";
import { adminLogin, createChat, createProject, createSoul } from "./lib/api";
import { addReviewGrant } from "./lib/control";
import { clickChatInList, loginInBrowser, shot } from "./lib/ui";

// ADR-0357：專案側欄看得到審查員記下的授權與完整原話，刪掉一筆之後重新整理也不會回來。
const SOUL = "GrantSoul";
const PROJECT = "grant-project";
const CHAT = "grant-chat";
const SOURCE = "grant-source-chat";
const QUOTE = "以後在這個專案跑 npm test 都不用問我";
const OTHER_QUOTE = "這段對話裡改 README 不用問";

test("專案側欄：看授權、打開出處、刪掉一筆", async ({ page }, info) => {
  const admin = await adminLogin();
  await createSoul(admin, SOUL);
  await createProject(admin, PROJECT, "授權專案", PROJECT);
  await createChat(admin, { id: SOURCE, title: "說這句話的對話", agentId: SOUL, projectId: PROJECT });
  await createChat(admin, { id: CHAT, title: "看授權的對話", agentId: SOUL, projectId: PROJECT });
  await loginInBrowser(page);
  await clickChatInList(page, "看授權的對話");
  await page.getByRole("button", { name: "工具面板" }).click();
  await page.getByRole("button", { name: "PROJECT" }).click();
  await expect(page.getByRole("region", { name: "給審查員的規則" })).toBeVisible();
  const panel = page.getByRole("region", { name: "不用再問的事" });
  await expect(panel).toHaveCount(0); // 一筆都沒有就不佔位置

  addReviewGrant({ id: "g1", projectId: PROJECT, sessionId: SOURCE, quote: QUOTE, scope: "在這個專案執行 npm test" });
  addReviewGrant({ id: "g2", projectId: PROJECT, sessionId: CHAT, quote: OTHER_QUOTE, scope: "改 README" });
  await page.getByRole("button", { name: "重新整理專案資料" }).click();
  await expect(panel.getByRole("listitem")).toHaveCount(2);
  const first = panel.getByRole("listitem").filter({ hasText: QUOTE });
  await first.scrollIntoViewIfNeeded();
  await expect(first).toContainText("審查員的理解： 在這個專案執行 npm test");
  await shot(page, info, "list", panel);

  const opened = page.locator('[aria-current="true"]').filter({ hasText: "說這句話的對話" });
  await expect(opened).toHaveCount(0);
  await first.getByRole("button", { name: "打開說這句話的對話：說這句話的對話" }).click();
  await expect(opened).toHaveCount(1);
  await expect(panel.getByRole("listitem")).toHaveCount(2); // 換到同一個專案的另一段對話，清單一樣
  await first.getByRole("button", { name: "刪除授權：在這個專案執行 npm test" }).click();
  const dialog = page.getByRole("dialog", { name: "刪掉這筆授權？" });
  await expect(dialog).toContainText(QUOTE);
  await shot(page, info, "confirm", dialog);
  await dialog.getByRole("button", { name: "刪掉" }).click();
  await expect(panel.getByRole("listitem")).toHaveCount(1);
  const reread = page.waitForResponse((res) => res.url().endsWith("/review-grants") && res.request().method() === "GET");
  await page.getByRole("button", { name: "重新整理專案資料" }).click();
  expect((await (await reread).json()).grants.map((grant: { id: string }) => grant.id)).toEqual(["g2"]);
  await expect(panel.getByRole("listitem")).toHaveCount(1);
  await expect(panel).toContainText(OTHER_QUOTE);
});

// PR-B2a：審查員記下或取消一筆，回覆下方有提示。提示先放好：這裡看存下的提示讀回來之後能不能展開全文、
// 直接刪掉；審查員真的記下一筆的流程在 cite-owner-message.spec.ts。
test("聊天裡的提示：展開看完整原話、直接刪掉", async ({ page }, info) => {
  const project = "grant-notice-project";
  const chat = "grant-notice-chat";
  const quote = `以後跑 npm test 不用問。${"說明".repeat(200)}最後一句`;
  const params = { project_id: project, scope: "在這個專案跑 npm test", quote: quote.slice(0, 300), quote_cut: 1 };
  const admin = await adminLogin();
  await createSoul(admin, "GrantNoticeSoul");
  await createProject(admin, project, "提示專案", project);
  const node = (id: string, parentId: string | null, childrenIds: string[], rest: object) => ({ id, parentId, childrenIds, ...rest });
  await createChat(admin, {
    id: chat,
    title: "有授權提示的對話",
    agentId: "GrantNoticeSoul",
    projectId: project,
    messages: {
      currentId: "a1",
      messages: {
        u1: node("u1", null, ["a1"], { role: "user", content: quote }),
        a1: node("a1", "u1", [], {
          role: "assistant",
          content: "測試跑完了。",
          notices: [
            { kind: "review_grant_created", params: { ...params, grant_id: "n1" } },
            { kind: "review_grant_revoked", params: { ...params, grant_id: "n0", scope: "改 README", quote: "改 README 不用問", quote_cut: 0 } },
          ],
        }),
      },
    },
  });
  addReviewGrant({ id: "n1", projectId: project, sessionId: chat, quote, scope: "在這個專案跑 npm test" });
  await loginInBrowser(page);
  await clickChatInList(page, "有授權提示的對話");

  const notices = page.getByTestId("turn-notice-list");
  await expect(notices).toContainText("審查員記下了以後不用再問的事：在這個專案跑 npm test");
  await expect(notices).toContainText("（後面還有）");
  await expect(notices).toContainText("審查員取消了一筆授權：改 README");
  await expect(notices).not.toContainText("最後一句");
  await notices.getByRole("button", { name: "看完整原話或刪除" }).click();
  await expect(notices.getByRole("listitem")).toContainText("最後一句");
  await shot(page, info, "notice", notices);
  await notices.getByRole("button", { name: "刪除授權：在這個專案跑 npm test" }).click();
  await page.getByRole("dialog", { name: "刪掉這筆授權？" }).getByRole("button", { name: "刪掉" }).click();
  await expect(notices.getByRole("status")).toContainText("這筆授權已經刪除，或不再有效。");
});
