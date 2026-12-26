/** 選好的文件送出時才存：帶上對話編號，回來的是能放進對話紀錄的附件（沒有 File、檔名是原本的）。 */
import { beforeEach, describe, expect, it, vi } from "vitest";
import { storeAttachment } from "../uploadFile";

const fetchTouka = vi.hoisted(() => vi.fn());
vi.mock("@/lib/connections", () => ({ fetchTouka, getActiveProxyUrl: () => "http://x" }));

const file = new File(["%PDF-1.4"], "合約.pdf", { type: "application/pdf" });
const picked = { type: "file_ref", url: "", name: "合約.pdf", size: file.size, mime: file.type, file };
const saved = { filename: "__-2.pdf", relpath: "outputs/uploads/s1/__-2.pdf", mime: "application/pdf", size: 8 };

describe("storeAttachment", () => {
  beforeEach(() => fetchTouka.mockReset());

  it("存一次：路徑照後端給的，檔名留著原本的，靈魂才知道哪個是哪個", async () => {
    fetchTouka.mockResolvedValue(new Response(JSON.stringify(saved)));
    expect(await storeAttachment(picked, "s1")).toStrictEqual({
      type: "file_ref", url: "", name: "合約.pdf", relpath: "outputs/uploads/s1/__-2.pdf", mime: "application/pdf", size: 8,
    });
    const [base, path, init] = fetchTouka.mock.calls[0];
    expect([base, path, init.method]).toEqual(["http://x", "/v1/chat/upload", "POST"]);
    expect([init.body.get("file").name, init.body.get("session_id")]).toEqual(["合約.pdf", "s1"]);
  });

  it.each([
    ["沒有附件", null],
    ["圖片", { type: "image", url: "data:image/png;base64,AAAA" }],
    ["以前存過的文件（編輯、重新產生）", { type: "file_ref", url: "", name: "a.pdf", relpath: "outputs/uploads/s1/a.pdf" }],
  ])("%s：原樣回、不上傳", async (_name, attachment) => {
    expect(await storeAttachment(attachment, "s1")).toBe(attachment);
    expect(fetchTouka).not.toHaveBeenCalled();
  });

  it("後端不收就丟錯，帶著原因，不假裝存好了", async () => {
    const detail = { code: "UPLOAD_UNSUPPORTED_TYPE", id: 4005 };
    fetchTouka.mockResolvedValue(new Response(JSON.stringify({ detail }), { status: 422 }));
    await expect(storeAttachment(picked, "s1")).rejects.toMatchObject({ status: 422, code: "UPLOAD_UNSUPPORTED_TYPE" });
  });
});
