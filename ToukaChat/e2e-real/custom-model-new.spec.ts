import { expect, test } from "@playwright/test";
import { adminLogin, disableHooks } from "./lib/api";
import { sandboxCustomModelText } from "./lib/control";
import { loginInBrowser, openSideMenu, shot } from "./lib/ui";

// 自訂模型頁：新增的、改到一半的不會不見；存幾次都是同一個；同名的不會蓋掉別的。

test("新增兩個自訂模型，來回切換都還在；名稱只有假名也不會換 ID，同名不會蓋掉別的", async ({ page }, info) => {
  await disableHooks(await adminLogin());
  await loginInBrowser(page);
  const open = async () => {
    await openSideMenu(page);
    await page.getByRole("menuitem", { name: "模型工坊", exact: true }).click();
  };
  const picker = page.getByRole("combobox").first();
  const name = page.getByText("模型名稱 (Model Name)").locator("..").getByRole("textbox");
  const add = page.getByRole("button", { name: "建立新模型" });
  /** 按存檔、等後端回覆，回傳存到哪個 ID。 */
  const save = async () => {
    const reply = page.waitForResponse((r) => r.request().method() === "POST" && r.url().includes("/ui/custom_models/"));
    await page.getByRole("button", { name: "Save Config" }).click();
    const url = new URL((await reply).url());
    expect((await reply).ok()).toBe(true);
    return decodeURIComponent(url.pathname.split("/").pop()!);
  };
  const storedName = (id: string) => (JSON.parse(sandboxCustomModelText(id, "config.json")) as { name: string }).name;

  await open();
  await add.click();
  await name.fill("さくら");
  await add.click();
  await name.fill("e2e_second");
  await picker.selectOption({ label: "さくら" });
  await expect(name).toHaveValue("さくら");
  const kana = await save();
  expect(await save()).toBe(kana);
  expect(storedName(kana)).toBe("さくら");

  await picker.selectOption({ label: "e2e_second" });
  await expect(name).toHaveValue("e2e_second");
  await shot(page, info, "custom-model-kept");
  expect(await save()).toBe("e2e_second");
  const before = sandboxCustomModelText("e2e_second", "config.json");

  // 清單讀不到時頁面上沒有它，照樣蓋不掉
  await page.route("**/ui/custom_models", (route) => route.fulfill({ status: 500, json: {} }));
  await page.reload();
  await open();
  await expect(name).toHaveValue("新模型");
  await name.fill("e2e_second");
  await page.getByRole("button", { name: "Save Config" }).click();
  await expect(page.getByText("模型 ID 已存在")).toBeVisible();
  await shot(page, info, "custom-model-same-name");
  expect(sandboxCustomModelText("e2e_second", "config.json")).toBe(before);

  await page.unroute("**/ui/custom_models");
  await page.reload();
  await open();
  for (const label of ["さくら", "e2e_second"]) {
    await picker.selectOption({ label });
    await expect(name).toHaveValue(label);
    await page.getByRole("button", { name: "Save Config" }).locator("..").getByRole("button").last().click();
    await expect(picker.getByRole("option", { name: label })).toHaveCount(0);
  }
});
