import { defineConfig, devices } from "@playwright/test";

// 真的 Touka、真的模型。沒有 trace 和錄影：裡面會有登入時打的密碼。
export default defineConfig({
  testDir: ".",
  testMatch: "after_update.live.ts",
  outputDir: process.env.AFTER_UPDATE_OUT ? `${process.env.AFTER_UPDATE_OUT}/results` : undefined,
  retries: 0,
  workers: 1,
  timeout: 600_000,
  expect: { timeout: 30_000 },
  reporter: "line",
  use: {
    ...devices["Desktop Chrome"],
    baseURL: "http://localhost:3001",
    headless: true,
    locale: "zh-TW",
    trace: "off",
    video: "off",
    screenshot: "off",
  },
});
