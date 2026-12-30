import { test } from "@playwright/test";
import fs from "node:fs";
import path from "node:path";
import plan from "./after_update.json";
import { afterUpdateCheck, type Step } from "./after_update";

// 會花錢：只由 scripts/after_update_check.py 帶起來（ADR-0344），不進任何自動測試。

function given(name: string): string {
  const value = process.env[name];
  if (!value) throw new Error(`${name} is not set; run scripts/after_update_check.py`);
  return value;
}

test("更新後代試", async ({ page }) => {
  const out = given("AFTER_UPDATE_OUT");
  const password = fs.readFileSync(given("AFTER_UPDATE_PASSWORD_FILE"), "utf8").replace(/^\uFEFF/, "").trim();
  const steps: Step[] = [];
  try {
    await afterUpdateCheck(page, { email: given("AFTER_UPDATE_ACCOUNT"), password }, plan, steps, {
      picture: async (name) => void (await page.screenshot({ path: path.join(out, `${name}.png`), animations: "disabled" })),
      // 檔案已經在就會失敗：同一版只送一次，跑壞了也不重來
      claim: () => fs.writeFileSync(path.join(out, "sent"), "", { flag: "wx" }),
    });
  } finally {
    fs.writeFileSync(path.join(out, "steps.json"), JSON.stringify(steps), "utf8");
  }
});
