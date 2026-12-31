import { expect, type Page, type Request } from "@playwright/test";
import { deflateSync, crc32 } from "node:zlib";
import type { MessageNode, TreeHistory } from "@/lib/tree_history";

// 很長的對話，和量它捲得穩不穩的工具（往上滑看家對話剪掉的部分，ADR-0302 修訂）。
// 每一則開頭都有自己的記號〔…〕，捲動時從畫面上認得出是哪一則。

const SCROLLER = "[data-virtuoso-scroller]";
const QUIET_MS = 200;
const NOTCH_LIMIT_MS = 2_000;
const WHEEL_PAUSE_MS = 50;
const MAX_WHEELS = 400;
const SEED_EPOCH_MS = 1_790_000_000_000;

export const asked = (prefix: string, n: number) => `〔${prefix}問${n}〕`;
export const answered = (prefix: string, n: number) => `〔${prefix}答${n}〕`;

/** 純色的 PNG（data URL）：`<img>` 載好才有高度，量得到「載進來之後變高」。 */
export function pngUrl(width: number, height: number, rgb: [number, number, number]): string {
  const chunk = (type: string, data: Buffer): Buffer => {
    const body = Buffer.concat([Buffer.from(type, "ascii"), data]);
    const [size, sum] = [Buffer.alloc(4), Buffer.alloc(4)];
    size.writeUInt32BE(data.length);
    sum.writeUInt32BE(crc32(body));
    return Buffer.concat([size, body, sum]);
  };
  const head = Buffer.alloc(13);
  head.writeUInt32BE(width, 0);
  head.writeUInt32BE(height, 4);
  head.set([8, 2], 8);
  const line = Buffer.concat([Buffer.from([0]), Buffer.concat(Array.from({ length: width }, () => Buffer.from(rgb)))]);
  const pixels = deflateSync(Buffer.concat(Array.from({ length: height }, () => line)));
  const file = Buffer.concat([
    Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]), chunk("IHDR", head), chunk("IDAT", pixels), chunk("IEND", Buffer.alloc(0)),
  ]);
  return `data:image/png;base64,${file.toString("base64")}`;
}

/** 回覆的樣子輪流換，高矮差很多：一句話、好幾段、清單、程式碼、表格。 */
const SHAPES = [
  () => "好，我記下來了。",
  () => Array.from({ length: 5 }, (_, i) => `第 ${i + 1} 段：把要做的事情寫清楚，做到一半停下來也接得回去，之後再看也看得懂。`.repeat(3)).join("\n\n"),
  () => Array.from({ length: 9 }, (_, i) => `- 第 ${i + 1} 件：確認過了`).join("\n"),
  () => `\`\`\`python\n${Array.from({ length: 14 }, (_, i) => `value_${i} = compute(${i})  # 第 ${i + 1} 行`).join("\n")}\n\`\`\``,
  () => ["| 項目 | 數量 | 說明 |", "|---|---|---|", ...Array.from({ length: 6 }, (_, i) => `| 第 ${i + 1} 項 | ${i * 3} | 放在櫃子裡 |`)].join("\n"),
];

/**
 * `rounds` 輪一問一答，由 1 編號。`withImage`、`withFile`、`withSteps` 是哪幾輪：那一輪的問題帶一張圖
 * （`image` 給了就用它）、帶一個上傳的檔、回答帶工具步驟。
 */
export function longHistory(
  prefix: string, rounds: number,
  { withImage = [], withFile = [], withSteps = [], image = () => pngUrl(640, 360, [70, 130, 180]) }:
    { withImage?: number[]; withFile?: number[]; withSteps?: number[]; image?: () => string } = {},
): TreeHistory {
  const nodes: MessageNode[] = Array.from({ length: rounds }, (_, i) => i + 1).flatMap((n): MessageNode[] => [
    {
      id: `${prefix}-q${n}`, parentId: null, childrenIds: [], role: "user", timestamp: SEED_EPOCH_MS + n * 60_000,
      content: `${asked(prefix, n)} 第 ${n} 件事情要怎麼做？`,
      ...(withImage.includes(n) ? { attachment: { type: "image", url: image(), name: `photo-${n}.png`, mime: "image/png" } } : {}),
      ...(withFile.includes(n) ? {
        attachment: { type: "file_ref", url: "", name: `合約 ${n}.pdf`, relpath: "outputs/uploads/chat/__.pdf", size: 2048, mime: "application/pdf" },
      } : {}),
    },
    {
      id: `${prefix}-a${n}`, parentId: null, childrenIds: [], role: "assistant", timestamp: SEED_EPOCH_MS + n * 60_000 + 9_000,
      content: `${answered(prefix, n)}\n\n${SHAPES[n % SHAPES.length]()}`,
      ...(withSteps.includes(n) ? {
        steps: [
          { id: `${prefix}-s${n}`, tool: "read", args: { scope: "personal", path: `notes-${n}.md` }, status: "success", result: `第 ${n} 輪讀到的筆記` },
        ],
      } : {}),
    },
  ]);
  nodes.forEach((node, i) => {
    node.parentId = nodes[i - 1]?.id ?? null;
    node.childrenIds = nodes[i + 1] ? [nodes[i + 1].id] : [];
  });
  return { messages: Object.fromEntries(nodes.map((node) => [node.id, node])), currentId: nodes.at(-1)!.id };
}

export interface Spot {
  /** 訊息開頭的記號；沒有記號的（假模型的回覆）是清單索引，上面多載入幾則也不會變。 */
  mark: string;
  /** 它的上緣離清單上緣多遠。 */
  y: number;
}

/** 畫面上每一則的記號與位置，由上到下。 */
export function visibleSpots(page: Page): Promise<Spot[]> {
  return page.evaluate((scroller) => {
    const area = document.querySelector(scroller)!.getBoundingClientRect();
    return [...document.querySelectorAll("[data-item-index]")].flatMap((item) => {
      const box = item.getBoundingClientRect();
      const mark = item.textContent?.match(/〔[^〕]+〕/)?.[0] ?? `#${item.getAttribute("data-item-index")}`;
      return box.bottom > area.top + 1 && box.top < area.bottom ? [{ mark, y: Math.round(box.top - area.top) }] : [];
    });
  }, SCROLLER);
}

/** 正在看的那一則：畫面最上面的。 */
export async function topSpot(page: Page): Promise<Spot> {
  return (await visibleSpots(page))[0] ?? { mark: "", y: 0 };
}

/**
 * 一路滾到最頂端，回傳看過的每一則（索引 → 記號，由舊到新）。索引不會因為上面多載入而變，
 * 所以連著就是沒有跳號，同一個記號出現在兩個索引就是重複。
 * 滑得比頁面快時，更早的那一頁還在路上：等它接上再看一次，才算到頂。
 */
export async function walkUp(page: Page): Promise<{ index: number; mark: string }[]> {
  const seen = new Map<number, string>();
  const asking = new Set<Request>();
  const started = (request: Request) => { if (request.url().includes("/earlier-messages")) asking.add(request); };
  const ended = (request: Request) => { asking.delete(request); };
  page.on("request", started).on("requestfinished", ended).on("requestfailed", ended);
  await wheelUntil(page, async () => {
    const items = await page.locator("[data-item-index]").evaluateAll((rows) => rows.map((item): [number, string] => [
      Number(item.getAttribute("data-item-index")), item.textContent?.match(/〔[^〕]+〕/)?.[0] ?? "",
    ]));
    for (const [index, mark] of items) seen.set(index, mark);
    if ((await scrollTop(page)) > 0) return false;
    await expect.poll(() => asking.size).toBe(0);
    await page.waitForTimeout(QUIET_MS);
    return (await scrollTop(page)) <= 0;
  });
  page.off("request", started).off("requestfinished", ended).off("requestfailed", ended);
  return [...seen].sort(([a], [b]) => a - b).map(([index, mark]) => ({ index, mark }));
}

export function scrollTop(page: Page): Promise<number> {
  return page.evaluate((scroller) => document.querySelector(scroller)!.scrollTop, SCROLLER);
}

export function distanceToBottom(page: Page): Promise<number> {
  return page.evaluate((scroller) => {
    const area = document.querySelector(scroller)!;
    return Math.round(area.scrollHeight - area.clientHeight - area.scrollTop);
  }, SCROLLER);
}

/** 滑鼠移到清單中間，之後的滾輪才滾到它。 */
export async function overList(page: Page): Promise<void> {
  const box = (await page.locator(SCROLLER).first().boundingBox())!;
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
}

/** 瀏覽器有，TypeScript 5.9 的型別還沒有。 */
declare const scheduler: { postTask(task: () => void, options: { priority: "user-blocking" }): Promise<void> };

/**
 * 每一格畫好之後記一次這一則的位置；連續相同的只留一個，不在畫面上是 null。
 * 記滿 `ms` 毫秒；`untilMoved` 是動了、又停下來 `QUIET_MS` 就結束（機器慢的時候滾輪會晚到）。
 * 用最優先的工作量，才會緊接在畫完之後：排在別的工作後面的話，機器慢時會量到清單補正到一半、沒有畫出來過的位置。
 */
export function trackSpot(page: Page, mark: string, ms: number, untilMoved = false): Promise<(number | null)[]> {
  return page.evaluate(({ scroller, mark, ms, quiet }) => new Promise<(number | null)[]>((resolve) => {
    const seen: (number | null)[] = [];
    const started = performance.now();
    let changed = started;
    const next = () => requestAnimationFrame(() => { void scheduler.postTask(measure, { priority: "user-blocking" }); });
    const measure = () => {
      const item = mark.startsWith("#")
        ? document.querySelector(`[data-item-index="${mark.slice(1)}"]`)
        : [...document.querySelectorAll("[data-item-index]")].find((each) => each.textContent?.includes(mark));
      const at = item ? Math.round(item.getBoundingClientRect().top - document.querySelector(scroller)!.getBoundingClientRect().top) : null;
      const now = performance.now();
      if (!seen.length || at !== seen.at(-1)) {
        seen.push(at);
        changed = now;
      }
      if (now - started > ms || (quiet && seen.length > 1 && now - changed > quiet)) resolve(seen);
      else next();
    };
    next();
  }), { scroller: SCROLLER, mark, ms, quiet: untilMoved ? QUIET_MS : 0 });
}

export interface SlowScroll {
  /** 滾了幾格。 */
  notches: number;
  /** 哪幾格正在看的那則偏掉超過 `limit`，偏多少。 */
  off: { mark: string; by: number; seen: (number | null)[] }[];
}

/**
 * 慢慢往上滾，一格一格看正在看的那一則有沒有照滾輪走：該在原位到往下一格之間，超出的就是閃了或跳了。
 * 滾到最頂端就停。
 */
export async function scrollUpSlowly(page: Page, notches: number, limit = 40, notch = 120): Promise<SlowScroll> {
  const off: SlowScroll["off"] = [];
  let done = 0;
  for (; done < notches && (await scrollTop(page)) > 0; done += 1) {
    const before = await topSpot(page);
    const tracked = trackSpot(page, before.mark, NOTCH_LIMIT_MS, true);
    await page.mouse.wheel(0, -notch);
    const seen = await tracked;
    const by = Math.max(0, ...seen.filter((at) => at !== null).map((at) => Math.max(before.y - at, at - (before.y + notch))));
    if (by > limit) off.push({ mark: before.mark, by, seen });
  }
  return { notches: done, off };
}

/** 一直滾到 `done` 為止；回傳一路上看過的記號，照先看到的順序（往上滾時由新到舊）。 */
export async function wheelUntil(page: Page, done: () => Promise<boolean>, by = -250): Promise<string[]> {
  const seen: string[] = [];
  await overList(page);
  for (let i = 0; i < MAX_WHEELS; i += 1) {
    for (const { mark } of (await visibleSpots(page)).reverse()) if (!seen.includes(mark)) seen.push(mark);
    if (await done()) return seen;
    await page.mouse.wheel(0, by);
    await page.waitForTimeout(WHEEL_PAUSE_MS);
  }
  throw new Error(`still not there after ${MAX_WHEELS} wheel notches; seen: ${seen.join(" ")}`);
}
