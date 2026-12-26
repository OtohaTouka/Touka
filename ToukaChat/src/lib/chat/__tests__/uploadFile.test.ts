/** 選好的文件送出時才存：帶上對話編號與這一輪的模型，回來的是能放進對話紀錄的附件（沒有 File）。 */
import { beforeEach, describe, expect, it, vi } from "vitest";
import { storeAttachment } from "../uploadFile";

const fetchTouka = vi.hoisted(() => vi.fn());
vi.mock("@/lib/connections", () => ({ fetchTouka, getActiveProxyUrl: () => "http://x" }));

const file = new File(["%PDF-1.4"], "report.pdf", { type: "application/pdf" });
const picked = { type: "file_ref", url: "", name: "report.pdf", size: file.size, mime: file.type, file };
const saved = { filename: "report-2.pdf", relpath: "outputs/uploads/s1/report-2.pdf", mime: "application/pdf", size: 8 };

describe("storeAttachment", () => {
  beforeEach(() => fetchTouka.mockReset());

  it("存一次：送出對話編號與模型，附件換成後端給的檔名與路徑", async () => {
    fetchTouka.mockResolvedValue(new Response(JSON.stringify(saved)));
    expect(await storeAttachment(picked, "s1", "Fay")).toStrictEqual({
      type: "file_ref", url: "", name: "report-2.pdf", relpath: "outputs/uploads/s1/report-2.pdf", mime: "application/pdf", size: 8,
    });
    const [base, path, init] = fetchTouka.mock.calls[0];
    expect([base, path, init.method]).toEqual(["http://x", "/v1/chat/upload", "POST"]);
    expect([init.body.get("file").name, init.body.get("session_id"), init.body.get("model")]).toEqual(["report.pdf", "s1", "Fay"]);
  });

  it.each([
    ["沒有附件", null],
    ["圖片", { type: "image", url: "data:image/png;base64,AAAA" }],
    ["以前存過的文件（編輯、重新產生）", { type: "file_ref", url: "", name: "a.pdf", relpath: "outputs/uploads/s1/a.pdf" }],
  ])("%s：原樣回、不上傳", async (_name, attachment) => {
    expect(await storeAttachment(attachment, "s1", "Fay")).toBe(attachment);
    expect(fetchTouka).not.toHaveBeenCalled();
  });

  it("後端不收就丟錯，不假裝存好了", async () => {
    fetchTouka.mockResolvedValue(new Response("{}", { status: 422 }));
    await expect(storeAttachment(picked, "s1", "Fay")).rejects.toThrow("422");
  });
});
