import { expect, test } from "@playwright/test";
import { adminLogin, createChat, createSoul, disableHooks, savedMessages } from "./lib/api";
import {
  FAKE_AFTER_TOOL_REPLY,
  FAKE_TEXT_REPLY,
  OLD_MESSAGE,
  OLD_MESSAGE_TAIL,
  OLD_MESSAGE_TOPIC,
  readOldMessageRequest,
} from "./lib/constants";
import { modelCalls, resetRecorders } from "./lib/control";
import { clickChatInList, loginInBrowser, newChatWith, sendMessage, shot } from "./lib/ui";

// ADR-0277（2026-12-26 修訂）：查以前的對話時，太長的訊息只列開頭、附一個編號；靈魂照抄編號再查，
// 就分段讀到全文。編號不是憑證：同一個人的另一個靈魂拿去也讀不到。
const SOUL = "RecallSoul";
const OTHER_SOUL = "NeighborSoul";
const OLD_CHAT = "read-old-message-chat";
const REQUEST = "E2E_SEQ_READ_OLD_MESSAGE:go 找出我以前寫給你的筆記，整篇讀完";
const PART_CHARS = 20_000; // 和 legacy_vault.py 的 FULL_TEXT_PART_CHARS 一樣

/** 這一輪每次問模型時，最後一則的文字：第一次是使用者的話，之後依序是每個工具結果。 */
async function turnTexts(request: string): Promise<string[]> {
  return (await modelCalls()).filter((call) => call.turnText.includes(request)).map((call) => call.lastText);
}

/** 一段裡的訊息文字：界線裡先是一行說明、一行時間與對話標題，其餘都是。 */
function partText(result: string): string {
  const inside = /<historical_data source="chat_conversation" trust="untrusted">\n.+\n.+」\n([\s\S]*)\n<\/historical_data>/;
  return result.match(inside)?.[1] ?? "";
}

test("以前寫的很長的訊息：靈魂查到之後分段讀到最後一句，別的靈魂拿同一個編號讀不到", async ({ page }, info) => {
  const admin = await adminLogin();
  await disableHooks(admin);
  await createSoul(admin, SOUL, ["memory_tools"]);
  await createSoul(admin, OTHER_SOUL, ["memory_tools"]);
  await createChat(admin, { id: OLD_CHAT, title: "以前的對話", agentId: SOUL });
  await resetRecorders();
  await loginInBrowser(page);
  await clickChatInList(page, "以前的對話");
  // 直接填進輸入框：一次貼上這麼長會收成附件，內容不在訊息文字裡，查不到
  await sendMessage(page, OLD_MESSAGE);
  await expect(page.getByText(FAKE_TEXT_REPLY)).toBeVisible();
  await expect.poll(async () => (await savedMessages(admin, OLD_CHAT)).map((message) => message.content))
    .toEqual([OLD_MESSAGE, FAKE_TEXT_REPLY]);

  // 新的對話：開頭帶給模型的內容裡沒有那一句，只能自己去讀
  await newChatWith(page, SOUL);
  await sendMessage(page, REQUEST);
  await expect(page.getByText(FAKE_AFTER_TOOL_REPLY)).toBeVisible();
  await shot(page, info, "read");
  const [opening] = (await modelCalls()).filter((call) => call.turnText.includes(REQUEST));
  expect(opening.allText).not.toContain(OLD_MESSAGE_TAIL);
  const [, listing, first, second, ...more] = await turnTexts(REQUEST);
  expect(more).toEqual([]);
  expect(listing).toContain('<historical_data source="conversation_search" trust="untrusted">');
  expect(listing).toContain(OLD_MESSAGE_TOPIC);
  expect(listing).not.toContain(OLD_MESSAGE_TAIL);
  const ref = listing.match(/message_ref=([0-9a-f]{16})/)?.[1] ?? "";
  expect(listing).toContain(`（全文 ${OLD_MESSAGE.length} 字，message_ref=${ref}）`);

  expect(partText(first)).toHaveLength(PART_CHARS);
  expect(partText(second)).toContain(OLD_MESSAGE_TAIL);
  expect(partText(first) + partText(second)).toBe(OLD_MESSAGE);

  await newChatWith(page, OTHER_SOUL);
  await sendMessage(page, readOldMessageRequest(ref));
  await expect.poll(async () => (await turnTexts(ref)).length).toBe(2);
  await expect(page.getByText(FAKE_AFTER_TOOL_REPLY)).toBeVisible();
  const others = (await modelCalls()).filter((call) => call.turnText.includes(ref));
  expect(others[1].lastText).toContain('"error_class": "resource_not_found"');
  expect(others[1].lastText).toContain("None of the messages you can search has that message_ref.");
  for (const call of others) {
    expect(call.allText).not.toContain(OLD_MESSAGE_TOPIC);
    expect(call.allText).not.toContain(OLD_MESSAGE_TAIL);
  }
  await shot(page, info, "other-soul");
});
