import { describe, it, expect } from "vitest";
import { buildUserTurnTree, continueFromUserNode } from "../stream_tree";
import type { ChatAttachment } from "../chat/attachment";
import type { TreeHistory } from "../tree_history";

const empty: TreeHistory = { messages: {}, currentId: null };

describe("buildUserTurnTree — attachment preservation (chat upload Phase 1)", () => {
  it("preserves text attachment fields (no longer stripped to type/url)", () => {
    const att: ChatAttachment = { type: "text", url: "", name: "notes.md", text: "hello", size: 5, mime: "text/markdown" };
    const { tree, userMsgId } = buildUserTurnTree(empty, { userText: "see file", attachment: att, parentId: null });
    const a = tree.messages[userMsgId].attachment;
    expect(a?.type).toBe("text");
    expect(a?.name).toBe("notes.md");
    expect(a?.text).toBe("hello"); // ← 之前的 {type,url} 複製會丟掉，這是回歸保護
    expect(a?.size).toBe(5);
    // 文字裡沒有附件的記號：後端靠 attachment 欄位知道有附件（ADR-0357，test_owner_citation_security）
    expect(tree.messages[userMsgId].content).toBe("see file");
  });

  it("still carries image attachment url", () => {
    const { tree, userMsgId } = buildUserTurnTree(empty, {
      userText: "",
      attachment: { type: "image", url: "data:img" },
      parentId: null,
    });
    expect(tree.messages[userMsgId].attachment?.url).toBe("data:img");
  });

  it("omits attachment when null", () => {
    const { tree, userMsgId } = buildUserTurnTree(empty, { userText: "hi", attachment: null, parentId: null });
    expect(tree.messages[userMsgId].attachment).toBeUndefined();
  });
});

describe("用 @檔案 附上內容的檔", () => {
  const sent = (mentionedFiles?: string[]) =>
    buildUserTurnTree(empty, { userText: "看 @a.md", mentionedFiles, attachment: null, parentId: null });

  it("記在 user 節點；沒有就沒有這個欄位", () => {
    const { tree, userMsgId } = sent(["a.md"]);
    expect(tree.messages[userMsgId].mentionedFiles).toEqual(["a.md"]);
    const plain = sent([]);
    expect(plain.tree.messages[plain.userMsgId]).not.toHaveProperty("mentionedFiles");
  });

  it("重新產生時補記這次才附上的，以前的不拿掉", () => {
    const { tree, userMsgId } = sent(["a.md"]);
    const files = (attached?: string[]) =>
      continueFromUserNode(tree, userMsgId, "看 @a.md", attached).messages[userMsgId].mentionedFiles;
    expect(files()).toEqual(["a.md"]);
    expect(files(["a.md", "b.md"])).toEqual(["a.md", "b.md"]);
  });
});
