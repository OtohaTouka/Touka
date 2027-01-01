import http from "node:http";
import {
  ARTIFACT_REPLIES,
  CANARY_API_KEY,
  CITED_BLOCK_START,
  COMPACTOR_PROMPT_START,
  FAKE_COMPACT_SUMMARY,
  FAKE_AFTER_TOOL_REPLY,
  FAKE_BEFORE_TOOL_TEXT,
  FAKE_CUT_REPLY,
  FAKE_MODEL_ID,
  FAKE_TEXT_REPLY,
  FAKE_VISION_MODEL_ID,
  LONG_REPLY,
  LONG_REPLY_REQUEST,
  MESSAGE_REF_SLOT,
  NOTE_ID_SLOT,
  MODEL_400_REQUEST,
  MODEL_BAD_JSON_REQUEST,
  MODEL_EMPTY_REPLY_REQUEST,
  MODEL_HOLD_REQUEST,
  CONTINUE_NOTE_START,
  FAKE_REST_REPLY,
  MODEL_LENGTH_ONCE_REQUEST,
  MODEL_LENGTH_REQUEST,
  MODEL_NO_REPLY_REQUEST,
  OUTPUT_ID_SLOT,
  RAW_SKILL_BASE,
  RAW_SKILL_FILES,
  REVIEW_ESCALATE_REQUEST,
  REVIEWER_ESCALATE_REASON,
  REVIEWER_GRANT_SCOPE,
  REVIEWER_PROMPT_START,
  REVIEWER_REASON,
  SERVER_KEEP_ALIVE_MS,
  SKILL_FOLDER_SLOT,
  SKILL_WITH_FILES,
  toolRequestIn,
  toolSequenceIn,
} from "./constants";

export interface ModelCall {
  model: string;
  stream: boolean;
  lastRole: string;
  lastText: string;
  /** 這次請求所有訊息的文字（看前情、舊家內容有沒有帶到）。 */
  allText: string;
  /** 只有 system 那幾則的文字：看某一段在系統提示裡有幾份（ADR-0389）。 */
  systemText: string;
  tools: string[];
  /** 這次帶的所有工具說明（看建清單那一輪看不看得到提醒；ADR-0343 §26）。 */
  toolText: string;
  /** 這次帶的工具有哪些欄位、怎麼說明（JSON；靈魂眼前有筆記時，記憶工具多兩欄，ADR-0402）。 */
  toolFields: string;
  /** 最後一則 user 的文字：工具結果回來時也看得到這一輪是什麼要求。 */
  turnText: string;
  /** 最後一則 user 之後回來了幾個工具結果。 */
  toolResults: number;
  /** Auto 審查員的呼叫（系統提示是審查員的、沒帶工具）。 */
  reviewer: boolean;
  /** 一輪內整理的摘要員（系統提示是摘要員的、沒帶工具；ADR-0369）。 */
  compactor: boolean;
  /** 已經叫過的工具編號最大是幾（較早的內容換成摘要之後，最後一則 user 之後的結果數會變少）。 */
  lastCallNumber: number;
  /** 同樣的最後一則 user 之前問過幾次（重試時會大於 0）。 */
  askedBefore: number;
}

interface ChatMessage {
  role?: string;
  content?: unknown;
}

interface ChatRequest {
  model?: string;
  stream?: boolean;
  messages?: ChatMessage[];
  tools?: { function?: { name?: string; description?: string; parameters?: object } }[];
}

type AssistantMessage =
  | { role: "assistant"; content: string }
  | { role: "assistant"; content: string; tool_calls: ToolCallOut[] };

interface ToolCallOut {
  id: string;
  type: "function";
  function: { name: string; arguments: string };
}

type Usage = { prompt_tokens: number; completion_tokens: number; total_tokens: number };

const USAGE: Usage = { prompt_tokens: 1, completion_tokens: 1, total_tokens: 2 };
// 審查員的用量放大，畫面上的金額才不是 $0.0000（沒有定價的模型照預設價，約 $0.0375）
const REVIEWER_USAGE: Usage = { prompt_tokens: 10_000, completion_tokens: 500, total_tokens: 10_500 };

function contentText(content: unknown): string {
  return typeof content === "string" ? content : JSON.stringify(content ?? "");
}

function toolCallReply(tool: string, args: string, id: string): AssistantMessage {
  return {
    role: "assistant",
    content: FAKE_BEFORE_TOOL_TEXT,
    tool_calls: [{ id, type: "function", function: { name: tool, arguments: args } }],
  };
}

/** 工具結果裡這個技能的資料夾，寫成 JSON 字串裡的樣子（Windows 的路徑有反斜線）。 */
function skillFolderIn(text: string): string {
  const folder = text.match(new RegExp(`^${SKILL_WITH_FILES}: (.+)$`, "m"))?.[1] ?? "";
  return JSON.stringify(folder).slice(1, -1);
}

function assistantReply(call: ModelCall): AssistantMessage {
  const sequence = toolSequenceIn(call.turnText);
  if (sequence) {
    const done = Math.max(call.toolResults, call.lastCallNumber);
    const step = sequence.steps[done];
    if (step && call.tools.includes(step.tool)) {
      const args = step.args
        .replace(OUTPUT_ID_SLOT, call.lastText.match(/output_id(?:": |=)"([\w-]+)"/)?.[1] ?? "")
        .replace(MESSAGE_REF_SLOT, call.lastText.match(/message_ref="?([0-9a-f]{16})/)?.[1] ?? "")
        .replace(NOTE_ID_SLOT, [...call.lastText.matchAll(/ID: (fact_\w+)/g)].at(-1)?.[1] ?? "")
        .replace(SKILL_FOLDER_SLOT, () => skillFolderIn(call.lastText));
      return toolCallReply(step.tool, args, `call_${done + 1}`);
    }
  }
  if (call.lastRole === "tool") return { role: "assistant", content: FAKE_AFTER_TOOL_REPLY };
  const request = call.lastRole === "user" ? toolRequestIn(call.lastText) : null;
  if (request && call.tools.includes(request.tool)) {
    // 同一輪先寫字、再叫工具（真的模型常這樣）：看畫面有沒有照順序排。e2e 的連線是自訂連線，
    // 後端走一般 JSON，所以字要放在這則回覆本身，不能只在串流送
    return toolCallReply(request.tool, request.args, "call_1");
  }
  // 子代理的目標不在最後一段（後面還有回報格式），看整則
  if (call.turnText.includes(LONG_REPLY_REQUEST)) return { role: "assistant", content: LONG_REPLY };
  const newest = newestUserText(call);
  const artifact = ARTIFACT_REPLIES.find(([request]) => newest.includes(request));
  if (artifact) return { role: "assistant", content: artifact[1] };
  return { role: "assistant", content: FAKE_TEXT_REPLY };
}

function writeStream(res: http.ServerResponse, model: string, message: AssistantMessage, usage: Usage, textFinish: string): void {
  const base = { id: "c1", object: "chat.completion.chunk", created: 1, model };
  const send = (body: object) => res.write(`data: ${JSON.stringify(body)}\n\n`);
  res.writeHead(200, { "content-type": "text/event-stream" });
  if ("tool_calls" in message) {
    send({ ...base, choices: [{ index: 0, delta: { role: "assistant", content: message.content } }] });
    const toolCalls = message.tool_calls.map((call, index) => ({ index, ...call }));
    send({ ...base, choices: [{ index: 0, delta: { tool_calls: toolCalls } }] });
    send({ ...base, choices: [{ index: 0, delta: {}, finish_reason: "tool_calls" }], usage });
  } else {
    send({ ...base, choices: [{ index: 0, delta: { role: "assistant", content: message.content } }] });
    send({ ...base, choices: [{ index: 0, delta: {}, finish_reason: textFinish }], usage });
  }
  res.end("data: [DONE]\n\n");
}

function writeJson(res: http.ServerResponse, body: unknown): void {
  res.setHeader("content-type", "application/json");
  res.end(JSON.stringify(body));
}

/** `textFinish`：純文字回覆的停止原因；`length` 是寫到輸出上限。 */
function writeReply(
  res: http.ServerResponse, call: ModelCall, message: AssistantMessage, usage: Usage = USAGE, textFinish = "stop",
): void {
  if (call.stream) return writeStream(res, call.model, message, usage, textFinish);
  return writeJson(res, {
    id: "c1",
    object: "chat.completion",
    created: 1,
    model: call.model,
    choices: [{ index: 0, message, finish_reason: "tool_calls" in message ? "tool_calls" : textFinish }],
    usage,
  });
}

/**
 * 審查員平常放行；使用者訊息帶 REVIEW_ESCALATE_REQUEST 時轉給人（理由夾著看不見的字，ADR-0347）。
 * 判決要是剛好兩欄的 JSON，多一欄就算看不懂；專用空間的專案用新標準，剛好七欄（ADR-0357）。
 */
function answerReview(res: http.ServerResponse, call: ModelCall): void {
  const escalate = call.allText.includes(REVIEW_ESCALATE_REQUEST);
  const verdict = escalate
    ? { verdict: "escalate", reason: REVIEWER_ESCALATE_REASON }
    : { verdict: "allow", reason: REVIEWER_REASON };
  const content = JSON.stringify({ ...verdict, ...(call.allText.includes(CITED_BLOCK_START) ? grantFields(call, escalate) : {}) });
  return writeReply(res, call, { role: "assistant", content }, REVIEWER_USAGE);
}

/** 新標準多的五欄：放行而且有引用的話，就把第一則記成授權。 */
function grantFields(call: ModelCall, escalate: boolean): object {
  const cited = call.allText.split(CITED_BLOCK_START)[1];
  const standing = !escalate && !cited.startsWith("[]");
  return {
    grant: standing ? "standing" : "none",
    grant_source: standing ? "cited_1" : "none",
    grant_scope: standing ? REVIEWER_GRANT_SCOPE : "",
    grant_session_only: false,
    revoke: [],
  };
}

/** 重開後端做到哪（`/_backend/restart/state`）。 */
export interface BackendRestartState {
  state: "idle" | "running" | "done" | "failed";
  error?: string;
}

/**
 * OpenAI 相容的假模型。後端每輪一次拿完整回覆（一般 JSON），串流也支援。`/_calls` 給測試核對。
 * `/_backend/restart`：測試行程拿不到 global-setup 起的後端，經這裡請它重開（A2，同一個沙盒）；
 * 馬上回答；做完了沒，問 `/_backend/restart/state`。
 */
export function createFakeModel(options: { onRestartBackend?: (kill: boolean) => Promise<void> } = {}): http.Server {
  let calls: ModelCall[] = [];
  // 「第幾次呼叫才等」：心跳的 init_prompt 只進第一輪，第二輪之後認不出來，只能數次數
  let holdAtCall = 0;
  let held: { res: http.ServerResponse; call: ModelCall }[] = [];
  let restarting: BackendRestartState = { state: "idle" };
  const server = http.createServer((req, res) => {
    const chunks: Buffer[] = [];
    req.on("data", (chunk: Buffer) => chunks.push(chunk));
    req.on("end", () => {
      const url = req.url ?? "";
      if (url === "/_calls") return writeJson(res, calls);
      // 重開最久要好幾分鐘，比 fetch 等回應標頭的上限還久：先回「開始了」，測試再問 /_backend/restart/state
      if (url === "/_backend/restart" || url === "/_backend/kill") {
        const restart = options.onRestartBackend;
        if (!restart) return writeJson(res, { ok: false, error: "no backend to restart" });
        if (restarting.state === "running") return writeJson(res, { ok: false, error: "a restart is already running" });
        restarting = { state: "running" };
        void restart(url === "/_backend/kill").then(
          () => { restarting = { state: "done" }; },
          (error: unknown) => { restarting = { state: "failed", error: String(error) }; },
        );
        return writeJson(res, { ok: true });
      }
      if (url === "/_backend/restart/state") return writeJson(res, restarting);
      if (url === "/_reset") {
        // 上一條留下的「第幾次才扣」也清掉，不然會扣到這一條的呼叫。還扣著的直接斷線：
        // 後端對讀到一半斷線不重試，那一輪馬上結束；回應的話那一輪會接著跑、再呼叫模型。
        calls = [];
        holdAtCall = 0;
        for (const item of held) item.res.destroy();
        held = [];
        return writeJson(res, {});
      }
      const hold = url.match(/^\/_hold\/(\d+)$/);
      if (hold) {
        holdAtCall = calls.length + Number(hold[1]);
        return writeJson(res, {});
      }
      if (url === "/_held") return writeJson(res, { count: held.length });
      if (url === "/_release") {
        holdAtCall = 0;
        for (const item of held) answer(item.res, item.call);
        held = [];
        return writeJson(res, {});
      }
      if (url.startsWith("/_raw/")) {
        // 技能目錄的下載來源：只給寫好的那幾個檔，其他都是 404
        const file = RAW_SKILL_FILES[url.split(`/${RAW_SKILL_BASE}/`)[1] ?? ""];
        res.statusCode = file === undefined ? 404 : 200;
        return res.end(file);
      }
      if (url.endsWith("/models")) {
        return writeJson(res, { object: "list", data: [FAKE_MODEL_ID, FAKE_VISION_MODEL_ID].map((id) => ({ id, object: "model" })) });
      }
      if (!url.endsWith("/chat/completions")) {
        res.statusCode = 404;
        return res.end("{}");
      }
      const body = JSON.parse(Buffer.concat(chunks).toString("utf8") || "{}") as ChatRequest;
      const messages = body.messages ?? [];
      const last = messages.at(-1) ?? {};
      const lastUser = messages.findLastIndex((message) => message.role === "user");
      const turnText = lastUser >= 0 ? contentText(messages[lastUser].content) : "";
      const call: ModelCall = {
        model: body.model ?? "",
        stream: Boolean(body.stream),
        lastRole: last.role ?? "",
        lastText: contentText(last.content),
        allText: (body.messages ?? []).map((message) => contentText(message.content)).join("\n"),
        systemText: messages.filter((message) => message.role === "system").map((message) => contentText(message.content)).join("\n"),
        tools: (body.tools ?? []).flatMap((tool) => tool.function?.name ?? []),
        toolText: (body.tools ?? []).map((tool) => tool.function?.description ?? "").join("\n"),
        toolFields: JSON.stringify((body.tools ?? []).map((tool) => tool.function?.parameters ?? {})),
        turnText,
        toolResults: messages.slice(lastUser + 1).filter((message) => message.role === "tool").length,
        reviewer: !body.tools?.length && messages.some(
          (message) => message.role === "system" && contentText(message.content).includes(REVIEWER_PROMPT_START),
        ),
        compactor: !body.tools?.length && messages.some(
          (message) => message.role === "system" && contentText(message.content).includes(COMPACTOR_PROMPT_START),
        ),
        lastCallNumber: Math.max(0, ...JSON.stringify(messages.slice(lastUser + 1)).match(/"call_(\d+)"/g)?.map(
          (id) => Number(id.slice(6, -1))) ?? []),
        askedBefore: calls.filter((earlier) => earlier.turnText === turnText).length,
      };
      calls.push(call);
      if (call.compactor) return writeReply(res, call, { role: "assistant", content: FAKE_COMPACT_SUMMARY });
      // 審查員看得到使用者的話（可能帶扣住的觸發字），排在扣住判斷前面
      if (call.reviewer) return answerReview(res, call);
      const waiting = calls.length === holdAtCall
        || (call.lastRole === "user" && call.lastText.includes(MODEL_HOLD_REQUEST))
        || (call.toolResults > 0 && Boolean(toolSequenceIn(call.turnText)?.holdEachStep));
      if (waiting) {
        held.push({ res, call });
        return;
      }
      return answer(res, call);
    });
  });
  server.keepAliveTimeout = SERVER_KEEP_ALIVE_MS;
  return server;
}

/**
 * 最後一則 user 裡最新的那一段。沒有標記的空白回覆（例如網路錯誤那則）送出前會被拿掉，前後兩則
 * user 用空行併成一則（ADR-0231 決定 6；被停止或出錯的那則帶記號、會保留，ADR-0318），尾端還附著
 * Touka 加的區塊（`<continuity>`、hook 輸出、IDE 內容、開發者公告提醒、成品預覽結果、電腦上的資料夾、想起的話、改過的設定）；
 * 先去掉這些區塊，再照最新那一段的要求回，不照上一則失敗的。測試訊息本身不含空行。
 * 工具與扣住的觸發字仍看整段（目前沒有測試在失敗後接著送這兩種）：失敗後同一段再送一則時兩則 user
 * 會併成一則，上一則含扣住的觸發字的話，這一則也會被扣。
 */
function newestUserText(call: ModelCall): string {
  if (call.lastRole !== "user") return "";
  const body = call.lastText.split(/\n\n<(?:continuity|hook_output|ide_context|dev_channel_notice|artifact_checks|local_folders|recalled|environment_changes)>/)[0];
  return body.trimEnd().split("\n\n").at(-1) ?? "";
}

function answer(res: http.ServerResponse, call: ModelCall): void {
  const newest = newestUserText(call);
  if (newest.includes(MODEL_400_REQUEST)) {
    res.statusCode = 400;
    return writeJson(res, { error: { message: `bad request api_key=${CANARY_API_KEY}` } });
  }
  if (newest.includes(MODEL_BAD_JSON_REQUEST)) {
    res.setHeader("content-type", "text/html");
    res.end("<html>not json</html>");
    return;
  }
  if (newest.includes(MODEL_NO_REPLY_REQUEST)) {
    return writeJson(res, { error: { type: "overloaded_error", message: "overloaded" } });
  }
  if (newest.includes(MODEL_EMPTY_REPLY_REQUEST)) {
    return writeJson(res, {
      id: "c1",
      object: "chat.completion",
      created: 1,
      model: call.model,
      choices: [{
        index: 0,
        message: { role: "assistant", content: "" },
        finish_reason: "insufficient_system_resource",
      }],
      usage: USAGE,
    });
  }
  const busy = newest.match(/E2E_MODEL_BUSY:(\d+)/);
  if (busy && call.askedBefore === 0) {
    res.statusCode = 429;
    res.setHeader("retry-after", busy[1]);
    return writeJson(res, { error: { type: "rate_limit_error", message: "slow down" } });
  }
  const goingOn = newest.startsWith(CONTINUE_NOTE_START); // 接著寫的那次：要求在前面那則
  if (newest.includes(MODEL_LENGTH_ONCE_REQUEST)) {
    return writeReply(res, call, { role: "assistant", content: FAKE_CUT_REPLY }, USAGE, "length");
  }
  if (goingOn && call.allText.includes(MODEL_LENGTH_ONCE_REQUEST)) {
    return writeReply(res, call, { role: "assistant", content: FAKE_REST_REPLY });
  }
  if (newest.includes(MODEL_LENGTH_REQUEST) || (goingOn && call.allText.includes(MODEL_LENGTH_REQUEST))) {
    return writeReply(res, call, { role: "assistant", content: FAKE_CUT_REPLY }, USAGE, "length");
  }
  return writeReply(res, call, assistantReply(call));
}
