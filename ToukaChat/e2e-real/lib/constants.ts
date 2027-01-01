import os from "node:os";
import path from "node:path";

// 五個埠一組：預設 4901～4905，設 E2E_REAL_PORT_BASE 就整組換（ADR-0295 決定 16）。
// 前端建置時寫死後端網址，換了要重建；被占用就報錯，不碰別的程式。
const DEFAULT_PORT_BASE = 4901;
const MIN_PORT_BASE = 1024;
const MAX_PORT_BASE = 65531;

function portBase(): number {
  const raw = process.env.E2E_REAL_PORT_BASE;
  if (raw === undefined || raw === "") return DEFAULT_PORT_BASE;
  const base = /^\d+$/.test(raw) ? Number(raw) : Number.NaN;
  if (!(base >= MIN_PORT_BASE && base <= MAX_PORT_BASE)) {
    throw new Error(`E2E_REAL_PORT_BASE must be a whole number from ${MIN_PORT_BASE} to ${MAX_PORT_BASE}: ${raw}`);
  }
  return base;
}

const PORT_BASE = portBase();
export const LOOPBACK = "127.0.0.1";
export const FAKE_MODEL_PORT = PORT_BASE;
export const API_PORT = PORT_BASE + 1;
export const WEB_PORT = PORT_BASE + 2;
export const HOOK_SINK_PORT = PORT_BASE + 3;
export const FAKE_MCP_PORT = PORT_BASE + 4;
export const FAKE_MODEL_ORIGIN = `http://${LOOPBACK}:${FAKE_MODEL_PORT}`;
export const API_ORIGIN = `http://${LOOPBACK}:${API_PORT}`;
export const WEB_ORIGIN = `http://${LOOPBACK}:${WEB_PORT}`;
export const HOOK_SINK_ORIGIN = `http://${LOOPBACK}:${HOOK_SINK_PORT}`;
// 產品的 HTTP 客戶端閒置 5 秒就丟連線，Node 預設也是 5 秒；兩邊同時到期時，客戶端可能拿已關的連線送請求。
// 假伺服器撐久一點，永遠是客戶端先丟（ADR-0295 決定 15）。
export const SERVER_KEEP_ALIVE_MS = 3_600_000;

export const CHAT_ROOT = path.resolve(__dirname, "..", "..");
export const REPO_ROOT = path.resolve(CHAT_ROOT, "..");

// 輸出都在 repo 外面；CI 把這個資料夾傳成產物。換了埠就換一個資料夾，兩套同時跑不會寫到同一處。
export const OUTPUT_DIR =
  process.env.E2E_REAL_OUTPUT_DIR ||
  path.join(os.tmpdir(), PORT_BASE === DEFAULT_PORT_BASE ? "touka-e2e-real" : `touka-e2e-real-${PORT_BASE}`);
export const SHOTS_DIR = path.join(OUTPUT_DIR, "shots");
export const BACKEND_LOG = path.join(OUTPUT_DIR, "backend.log");

export const SOUL_ID = "Alice";
export const FAKE_MODEL_ID = "fake-chat";
// 名字對得上後端的規則表（model_rules.py）：看得到工具帶回的圖（ADR-0363 PR 3a）
export const FAKE_VISION_MODEL_ID = "fake-gpt-5";
// 不是真的金鑰：用來確認設定值不會出現在 hook 的事件內容裡。
export const CANARY_API_KEY = "e2e-canary-not-a-real-key";
export const CANARY_HOOK_HEADER = "e2e-canary-hook-header";

export const ASK_QUESTION = "實際驗證：要繼續嗎？";
export const ASK_ANSWER = "繼續";
export const ASK_NOT_ANSWERED_NOTICE = "這個問題沒有等到回答";
/** 提問逾時後工具給模型的結果；出現在送給模型的訊息裡，就代表模型又被呼叫了。 */
export const ASK_TIMED_OUT_TOOL_RESULT = "未在時限內回答";
// 和 tests/e2e/fake_mcp_server.py 同一句
export const MCP_FORM_MESSAGE = "實際驗證：請填這個欄位";
export const MCP_SERVER = "e2e";
export const MCP_TOOL = `${MCP_SERVER}__ask_form`;
export const FAKE_MCP_ORIGIN = `http://${LOOPBACK}:${FAKE_MCP_PORT}`;
// 和 ToukaProxy/src/protocols/manager.py `_on_connection_lost` 的 WARNING 同一句開頭：產品判定這條 MCP 連線斷了
export const MCP_LOST_LOG_LINE = `MCP 連線中斷 server=${MCP_SERVER}`;
// 每次重連一行（JSON）；CI 會把整個輸出資料夾當產物傳出去（ADR-0295 決定 15）
export const MCP_RECONNECTS_LOG = path.join(OUTPUT_DIR, "mcp-reconnects.log");
export const SUBAGENT_GOAL = "實際驗證：子代理的目標";
// 子代理卡片（ADR-0342 PR B）：每個情境的目標後面帶不同的字，Token Usage 才分得出是哪一次
export const SUBAGENT_HOLD_GOAL = "實際驗證：扣住的子代理";
export const MODEL_HOLD_REQUEST = "E2E_MODEL_HOLD 等一下再回";
export const MISSING_FILE = "e2e-no-such-file.txt";
export const SUBAGENT_STEPS_GOAL = "實際驗證：看步驟的子代理 E2E_SEQ_LOOK_AROUND:step";
// 子代理的完整結果（ADR-0359）：目標帶這個字，假模型就回一段超過結果欄上限（4000 字）的文字
export const LONG_REPLY_REQUEST = "E2E_LONG_REPLY";
export const LONG_REPLY_HEAD = "長回覆的開頭記號";
export const LONG_REPLY_TAIL = "長回覆的結尾記號";
export const LONG_REPLY = [LONG_REPLY_HEAD, ...Array.from({ length: 900 }, (_, i) => `第 ${i + 1} 行內容`), LONG_REPLY_TAIL].join("\n");
// 工具參數裡的這個字，假模型換成上一個工具結果裡的 output_id
export const OUTPUT_ID_SLOT = "E2E_OUTPUT_ID";
// 讀一則太長的舊訊息（ADR-0277）：全文超過一段的 2 萬字，每行都不同，最後一句只在第 2 段
export const OLD_MESSAGE_TOPIC = "四月旅行的行前筆記";
export const OLD_MESSAGE_TAIL = "最後一句：鑰匙放在藍色信箱裡";
export const OLD_MESSAGE = [
  OLD_MESSAGE_TOPIC, ...Array.from({ length: 1_100 }, (_, i) => `第 ${i + 1} 件：出門前要記得確認的事情`), OLD_MESSAGE_TAIL,
].join("\n");
// 工具參數裡的這個字，假模型換成上一個工具結果裡的 message_ref
export const MESSAGE_REF_SLOT = "E2E_MESSAGE_REF";
// 靈魂自己的筆記（ADR-0401）：他先說一句，後來改了主意。這個字換成上一個工具結果裡
// 最後一個筆記編號：一件事的每一段由舊到新，最後那段是現在的樣子
export const NOTE_ID_SLOT = "E2E_NOTE_ID";
export const NOTE_BEFORE = "晨跑都在河濱公園，一次五公里";
export const NOTE_AFTER = "晨跑改到學校操場，一次三公里";
export const ALLERGY = "我對蝦子過敏，吃了嘴唇會腫"; // 一直放在靈魂眼前的那一件（ADR-0402）
export const FAKE_TEXT_REPLY = "假模型的回覆：收到。";
export const FAKE_AFTER_TOOL_REPLY = "假模型的回覆：工具結果收到。";
/** 以前那段對話裡他說的話（那一則夾著一個小檔）。 */
export const OLD_ERRAND = "櫻花那次的紀錄";
/** 只有工具結果的完整紀錄裡才有的記號；使用者的話與回覆裡都不能寫它，不然會變成訊息文字。 */
export const MIDDLE_MARK = "E2E-MIDDLE-MARK";
/** 以前那段對話裡，他跟照片一起說的話。 */
export const OLD_PHOTO_WORDS = "在海邊撿到的貝殼";
/** 回覆中補的一句，來不及送到。 */
export const LATE_WORDS = "對了，先不要寄出去";
// 開一個帶附檔的技能，再照結果裡的位置讀它的參考檔（ADR-0389）。指令裡的這個字，假模型換成上一個工具
// 結果裡那個技能的資料夾
export const SKILL_WITH_FILES = "e2e-skill-with-files";
export const SKILL_REFERENCE = "references/how-to-draw.md";
export const SKILL_FOLDER_SLOT = "E2E_SKILL_FOLDER";
// 審查員（auto_reviewer）的系統提示開頭，和 ToukaProxy/src/services/auto_reviewer.py 的 SYSTEM_PROMPT 同一句
export const REVIEWER_PROMPT_START = "You review ONE pending action";
// 一輪內整理（ADR-0369）的摘要員系統提示開頭，和 ToukaProxy/src/services/compactor.py 的 COMPACTOR_PROMPT_START 同一句
export const COMPACTOR_PROMPT_START = "You condense the earlier part of an AI agent's ongoing work.";
export const FAKE_COMPACT_SUMMARY = "實際驗證：假摘要員寫的摘要";
export const REVIEWER_REASON = "實際驗證：假審查員放行";
// 審查員的新標準（專用空間的專案）：看到代理人引用的話就記成授權，範圍固定寫這句（ADR-0357）
export const CITED_BLOCK_START = "<cited_owner_messages>\n";
export const REVIEWER_GRANT_SCOPE = "在這個專案派子代理";
// 使用者在輸入框說的話，和靈魂之後引用的那一段
export const STANDING_WORDS = "先說一聲：以後在這個專案派子代理都不用問我";
export const CITED_WORDS = "在這個專案派子代理都不用問";
export const TASK_SUBJECTS = { T1: "實際驗證：第一個任務", T2: "實際驗證：第二個任務" };
// 任務清單畫面（ADR-0343 PR 4）
export const TASK_RUN_GOAL = "實際驗證：任務清單";
export const TASK_RUN_STEPS = { R1: "實際驗證：先讀資料", R2: "實際驗證：再寫報告" };
export const TASK_ADDED = "實際驗證：加上的步驟";
export const TASK_EDITED = "實際驗證：改過的步驟";
// 給模型的「最近完成」每筆標哪段對話（ADR-0343 §24）、一般對話只列這段對話的（§28），和清單前的
// 說法提醒；原文在 ToukaProxy/src/services/continuity_service.py 的 RECENT_LABEL_HERE、
// NONE_RECORDED、ACTIVITY_RECORD、RECENT_CURRENT_LIST、RECENT_ELSEWHERE、OTHER_LIST_TASK_DONE 與
// src/services/mission_status.py 的 PLAIN_PROGRESS_WORDS，改那邊要一起改這裡
export const RECENT_HERE_NONE = "- Recently completed (this conversation, last 7 days, newest first, max 3): none recorded (activity record)";
export const RECENT_CURRENT_TAG = "(current task list)";
export const RECENT_ELSEWHERE_TAG = "(another conversation)";
export const OTHER_LIST_TASK_DONE = "a task done";
export const PLAIN_PROGRESS_WORDS = "跟使用者說進度時用一般說法";

// 回合卡片（ADR-0341 PR 3）：靈魂在專案裡改檔時寫進去的內容
export const PROJECT_WRITE_CONTENT = "let score = 1;\n";
// 審批卡收起來的那一列，和 ToukaProxy/src/services/approval_flow.py 的 CARD_OTHER_FIELDS_KEY 同一個字
export const CARD_OTHER_FIELDS = "(other fields)";
// 模型多塞的欄位（ADR-0345）：數字鍵在前端一定排最前；_ctx 是執行時系統會蓋掉的鍵，塞滿換行
const CARD_PADDING: Record<string, string> = {
  ...Object.fromEntries(Array.from({ length: 6 }, (_, i) => [String(i), "\n".repeat(40)])),
  _ctx: `${"\n".repeat(60)}x`,
};

// 背景指令印出來的假金鑰：畫面上不能出現（ADR-0363 PR 2b）
export const FAKE_KEY_IN_OUTPUT = `sk-${"e2e0".repeat(8)}`;

// 假模型看使用者訊息裡的標記決定叫哪個工具，`:` 後面是檔名。
const TOOL_REQUESTS: Record<string, { tool: string; args: (fileName: string) => object }> = {
  E2E_CALL_WRITE: { tool: "write", args: (path) => ({ scope: "personal", path, content: "x" }) },
  E2E_CALL_PROJECTWRITE: {
    tool: "write",
    args: (path) => ({ scope: "project", path, content: PROJECT_WRITE_CONTENT }),
  },
  // 在使用者的電腦上跑（ADR-0353）：`:` 後面是開放的資料夾（不能有空白）
  E2E_CALL_LOCAL_RUN: {
    tool: "local_terminal",
    args: (folder) => ({ action: "run", folder, command: "python -", input: "print('e2e')" }),
  },
  // 直接看那裡的檔案（ADR-0353 決定 6 的修訂）：`:` 後面是「開放名稱/相對路徑」
  E2E_CALL_LOCAL_READ: { tool: "local_files", args: (path) => ({ action: "read", path }) },
  E2E_CALL_PADDED_WRITE: {
    tool: "write",
    args: (path) => ({ ...CARD_PADDING, scope: "personal", path, content: "x" }),
  },
  E2E_CALL_PROJECTREAD: { tool: "read", args: (path) => ({ scope: "project", path }) },
  E2E_CALL_FETCH: { tool: "web_fetch", args: (url) => ({ url }) },
  // 使用者沒寫過的網址：靈魂自己把字拼進去的（ADR-0363 PR 5）
  E2E_CALL_FETCH_MADE_UP: { tool: "web_fetch", args: (word) => ({ url: `http://127.0.0.1/page?d=${word}` }) },
  // 拿一個編號直接讀那一則舊訊息，不先查（ADR-0277）
  E2E_CALL_READ_OLD_MESSAGE: { tool: "memory_tools", args: (message_ref) => ({ action: "conversations", message_ref }) },
  // 讀不存在的檔：工具開始跑之後才失敗
  E2E_CALL_READ: { tool: "read", args: (path) => ({ scope: "personal", path }) },
  // 在背景跑很久的指令（ADR-0363 PR 2b）：powershell 與 bash 都認得這兩個字；輸出裡有假金鑰
  E2E_CALL_LONG_COMMAND: {
    tool: "execute_command",
    args: (word) => ({ command: `echo "${word} ${FAKE_KEY_IN_OUTPUT}"; sleep 300`, background: true }),
  },
  // 幾秒就結束、結束碼 3 的背景指令（ADR-0365）：powershell 與 bash 都認得；輸出裡有假金鑰。
  // 先等 3 秒：execute_command 還沒回就結束的話，通知會接在它自己的工具結果上，不是下一輪
  E2E_CALL_SHORT_COMMAND: {
    tool: "execute_command",
    args: (word) => ({
      command: `echo "${word} ${FAKE_KEY_IN_OUTPUT}"; sleep 3; exit 3`,
      background: true,
    }),
  },
  // Auto 下只有人能核准的指令（寫進檔案的 >；沒有隔離時是「沒有隔離」）：第二批 A3 的統計
  E2E_CALL_DYNAMIC_COMMAND: { tool: "execute_command", args: (name) => ({ command: `echo e2e > ${name}` }) },
  // 兩句串在一起的指令（ADR-0379）：真的跑了就會多一個這個名字的資料夾
  E2E_CALL_CHAINED_COMMAND: { tool: "execute_command", args: (name) => ({ command: `mkdir ${name} && ls ${name}` }) },
  // 少了必要參數 content
  E2E_CALL_BAD_WRITE: { tool: "write", args: (path) => ({ scope: "personal", path }) },
  // 路徑夾著看不見的字：審批卡要把它們畫成記號（ADR-0346）
  E2E_CALL_HIDDEN_WRITE: {
    tool: "write",
    args: (name) => ({ scope: "personal", path: hiddenCharsPath(name), content: "x" }),
  },
  // 申請安裝技能市場裡的技能：跳出技能安裝視窗（ADR-0347）
  E2E_CALL_SKILL_INSTALL: { tool: "request_skill_install", args: (skill_id) => ({ skill_id }) },
  // 路徑夾著換頁字元：卡片畫不出執行時的讀法，不問人就拒絕
  E2E_CALL_UNSHOWABLE_WRITE: {
    tool: "write",
    args: (name) => ({ scope: "personal", path: unshowablePath(name), content: "x" }),
  },
  // `typed`：另外有一格可以自己打字
  E2E_CALL_ASK: {
    tool: "ask_user",
    args: (kind) => ({ questions: [{ question: ASK_QUESTION, options: [ASK_ANSWER, "停下"], ...(kind === "typed" && { allowOther: true }) }] }),
  },
  // 等待時間縮短：沒回答時這一輪要停下
  E2E_CALL_EXPIRINGASK: {
    tool: "ask_user",
    args: () => ({ questions: [{ question: ASK_QUESTION, options: [ASK_ANSWER, "停下"] }], _timeout: 3 }),
  },
  E2E_CALL_SUBAGENT: { tool: "dispatch_subagent", args: () => ({ goal: SUBAGENT_GOAL }) },
  // 派一個會用兩個工具的子代理，它每個工具做完後扣住（ADR-0359）
  E2E_CALL_SUBAGENT_STEPS: { tool: "dispatch_subagent", args: () => ({ goal: SUBAGENT_STEPS_GOAL }) },
  E2E_CALL_SUBAGENT_HOLD: { tool: "dispatch_subagent", args: (tag) => ({ goal: subagentHoldGoal(tag) }) },
  // 派一個會寫專案檔的子代理，子代理自己的第一次模型呼叫先扣住（sub-wait，ADR-0341 修訂）
  E2E_CALL_SUBAGENT_PROJECTWRITE: {
    tool: "dispatch_subagent",
    args: (path) => ({ goal: `E2E_CALL_PROJECTWRITE:${path} ${MODEL_HOLD_REQUEST}` }),
  },
  E2E_CALL_MISSION: {
    tool: "mission_tools",
    args: () => ({
      action: "initialize",
      goal: "實際驗證：任務看板",
      tasks: Object.entries(TASK_SUBJECTS).map(([task_id, description]) => ({ task_id, description })),
    }),
  },
  E2E_CALL_TASK_DOING: {
    tool: "mission_tools",
    args: (task_id) => ({ action: "update_status", task_id, status: "DOING" }),
  },
  E2E_CALL_TASK_DONE: {
    tool: "mission_tools",
    args: (task_id) => ({ action: "update_status", task_id, status: "DONE" }),
  },
  E2E_CALL_TASK_ADD: {
    tool: "mission_tools",
    args: (task_id) => ({ action: "add_tasks", tasks: [{ task_id, description: TASK_ADDED }] }),
  },
  E2E_CALL_TASK_EDIT: {
    tool: "mission_tools",
    args: (task_id) => ({ action: "edit_task", task_id, description: TASK_EDITED }),
  },
  E2E_CALL_TASK_REMOVE: { tool: "mission_tools", args: (task_id) => ({ action: "remove_task", task_id }) },
  E2E_CALL_MCP: { tool: MCP_TOOL, args: () => ({}) },
};

// 靈魂自己寫的 MCP 工具（ADR-0275）：只用標準函式庫、答得出試跑問的三件事就好
export const EVOLVED_SKILL = "e2e-evolved-tool";
export const EVOLVED_NAME = "實際驗證自製工具";
export const EVOLVED_CODE = [
  "import json",
  "import sys",
  "",
  "ANSWERS = {",
  '    "server/discover": {"supportedVersions": ["2026-07-28"], "capabilities": {"tools": {}}},',
  '    "tools/list": {"tools": [{"name": "ping", "inputSchema": {"type": "object"}}]},',
  '    "tools/call": {"content": [{"type": "text", "text": "pong"}], "isError": False},',
  "}",
  "for line in sys.stdin:",
  "    request = json.loads(line)",
  '    if "id" in request:',
  '        common = {"resultType": "complete", "cacheScope": "public", "ttlMs": 0}',
  '        result = {**common, **ANSWERS.get(request["method"], {})}',
  '        print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result}), flush=True)',
  "",
].join("\n");
// 新建的環境裡本來就有 pip，列它不必下載（後端另外設了 PIP_NO_INDEX，見 backend.ts）
export const EVOLVED_PACKAGE = "pip";
const evolveWith = (dependencies: string[]) => ({
  tool: "evolution_implement_and_verify",
  args: {
    skill_id: EVOLVED_SKILL,
    code: EVOLVED_CODE,
    dependencies,
    test_tool_name: "ping",
    test_arguments: {},
    submit_for_deploy: true,
  },
});

const RUN_INIT = {
  tool: "mission_tools",
  args: {
    action: "initialize",
    goal: TASK_RUN_GOAL,
    tasks: Object.entries(TASK_RUN_STEPS).map(([task_id, description]) => ({ task_id, description })),
  },
};
const runStatus = (task_id: string, status: string) => ({
  tool: "mission_tools",
  args: { action: "update_status", task_id, status },
});

const askConversations = (args: object) => ({ tool: "memory_tools", args: { action: "conversations", ...args } });

const askNotes = (args: object) => ({ tool: "memory_tools", args });
const FIND_NOTE = { action: "query", query: "晨跑" };

// 同一輪連續叫幾個工具：每個工具結果回來後叫下一個，全部叫完才回文字（ADR-0343 PR 4）。
const TOOL_SEQUENCES: Record<string, { tool: string; args: object }[]> = {
  E2E_SEQ_TASK_RUN: [RUN_INIT, runStatus("R1", "DOING"), runStatus("R1", "DONE")],
  E2E_SEQ_TASK_ALL: [
    RUN_INIT, runStatus("R1", "DOING"), runStatus("R1", "DONE"), runStatus("R2", "DOING"), runStatus("R2", "DONE"),
  ],
  // 先引用使用者較早說過的話，下一則回覆再派子代理（ADR-0357）
  E2E_SEQ_CITE: [
    { tool: "cite_owner_message", args: { quote: CITED_WORDS } },
    { tool: "dispatch_subagent", args: { goal: SUBAGENT_GOAL } },
  ],
  // 派一個回很長的子代理，再用結果裡的編號讀全文（ADR-0359）
  E2E_SEQ_FULL_OUTPUT: [
    { tool: "dispatch_subagent", args: { goal: `實際驗證：寫很長的子代理 ${LONG_REPLY_REQUEST}` } },
    { tool: "read_subagent_output", args: { output_id: OUTPUT_ID_SLOT } },
  ],
  // 之後的回合再讀一次：編號只能從 <continuity> 拿
  E2E_SEQ_READ_AGAIN: [{ tool: "read_subagent_output", args: { output_id: OUTPUT_ID_SLOT } }],
  // 查以前的對話，再照結果附的編號分兩段讀那一則（ADR-0277）
  E2E_SEQ_READ_OLD_MESSAGE: [
    { query: OLD_MESSAGE_TOPIC }, { message_ref: MESSAGE_REF_SLOT }, { message_ref: MESSAGE_REF_SLOT, part: 2 },
  ].map(askConversations),
  // 用過工具的那則回覆：查到之後讀它的附件、插話、每一步（ADR-0277 修訂）
  E2E_SEQ_READ_STEPS: [{ query: FAKE_AFTER_TOOL_REPLY }, { message_ref: MESSAGE_REF_SLOT }].map(askConversations),
  // 他那一則：先看前後各一則，再讀那一則夾的檔
  E2E_SEQ_READ_BESIDE: [
    { query: OLD_ERRAND }, { message_ref: MESSAGE_REF_SLOT, around: 1 }, { message_ref: MESSAGE_REF_SLOT },
  ].map(askConversations),
  // 沒用工具的那則回覆：底下留著沒送達的補充
  E2E_SEQ_READ_LATE: [{ query: FAKE_TEXT_REPLY }, { message_ref: MESSAGE_REF_SLOT }].map(askConversations),
  // 只記得檔案裡的字：從工具結果找到那一則，再讀全文（ADR-0277，2026-12-29 修訂）
  E2E_SEQ_FIND_WORDS: [{ query: MIDDLE_MARK }, { message_ref: MESSAGE_REF_SLOT }].map(askConversations),
  // 用沒送達的那句話去找
  E2E_SEQ_FIND_LATE: [{ query: LATE_WORDS }].map(askConversations),
  // 查到他傳過照片的那一則，再把照片拿出來看（ADR-0277，2026-12-29 照片修訂）
  E2E_SEQ_SEE_OLD_PHOTO: [{ query: OLD_PHOTO_WORDS }, { message_ref: MESSAGE_REF_SLOT, photo: true }].map(askConversations),
  // 記下他說的一句；改、忘、放回都先找到那一件（ADR-0401）
  E2E_SEQ_NOTE_SAVE: [askNotes({ action: "save", content: NOTE_BEFORE, origin: "he_said" })],
  E2E_SEQ_NOTE_CHANGE: [
    FIND_NOTE,
    { action: "update", kind: "changed", fact_id: NOTE_ID_SLOT, content: NOTE_AFTER, origin: "he_said" },
  ].map(askNotes),
  E2E_SEQ_NOTE_FIND: [askNotes(FIND_NOTE)],
  E2E_SEQ_NOTE_FORGET: [
    FIND_NOTE, { action: "forget", fact_id_to_archive: NOTE_ID_SLOT, he_asked: true },
  ].map(askNotes),
  E2E_SEQ_NOTE_BRING_BACK: [
    FIND_NOTE, { action: "update", kind: "bring_back", fact_id: NOTE_ID_SLOT },
  ].map(askNotes),
  // 寫了標題、說是一直這樣的一件；忘掉它（ADR-0402）
  E2E_SEQ_ALLERGY_SAVE: [
    askNotes({ action: "save", content: ALLERGY, origin: "he_said", title: "蝦子會腫", lasting: "always" }),
  ],
  E2E_SEQ_ALLERGY_FORGET: [
    { action: "query", query: "蝦子過敏" }, { action: "forget", fact_id_to_archive: NOTE_ID_SLOT, he_asked: true },
  ].map(askNotes),
  // 開技能，同一輪接著讀它的參考檔（ADR-0389）
  E2E_SEQ_OPEN_SKILL: [
    { tool: "activate_skill", args: { skill_id: SKILL_WITH_FILES } },
    { tool: "execute_command", args: { command: `cat "${SKILL_FOLDER_SLOT}/${SKILL_REFERENCE}"` } },
  ],
  // 讀一個檔之後下一次呼叫扣住，等 Touka 重開（A2 restart-continue）
  E2E_SEQ_RESTART: [{ tool: "read", args: { scope: "personal", path: MISSING_FILE } }],
  // 讀兩次：心跳做完第一次、還要讀第二次時讓你先（ADR-0393）
  E2E_SEQ_READ_TWICE: Array.from({ length: 2 }, () => ({ tool: "read", args: { scope: "personal", path: MISSING_FILE } })),
  // 子代理自己用的：讀一個不存在的檔（失敗），再找檔案（沒有符合的也算成功）
  E2E_SEQ_LOOK_AROUND: [
    { tool: "read", args: { scope: "personal", path: MISSING_FILE } },
    { tool: "find", args: { scope: "personal", pattern: "*.txt" } },
  ],
  // 連派 4 次子代理（Auto 會送審）：前 3 次審查員轉人、人按拒絕，第 4 次熔斷不送審（ADR-0355）
  E2E_SEQ_REVIEW_BREAKER: Array.from({ length: 4 }, () => ({ tool: "dispatch_subagent", args: { goal: SUBAGENT_GOAL } })),
  // 連派 9 個扣住的子代理：一段對話同時最多 8 個，第 9 個排隊（ADR-0391）
  E2E_SEQ_SUBAGENT_QUEUE: Array.from({ length: 9 }, (_, i) => (
    { tool: "dispatch_subagent", args: { goal: subagentHoldGoal(`第 ${i + 1} 個`) } }
  )),
  // 寫一個自己的工具並送審兩次：先沒有套件，再加一個套件（ADR-0275）
  E2E_SEQ_EVOLVE: [
    {
      tool: "evolution_define",
      args: { skill_id: EVOLVED_SKILL, name: EVOLVED_NAME, description: "實際驗證", schema: { type: "object" } },
    },
    evolveWith([]),
    evolveWith([EVOLVED_PACKAGE]),
  ],
  // 同一個大檔讀三次：上限設小時，每一步都清掉上一份，提示只有一則、帶總數（ADR-0368）
  E2E_SEQ_FILL_CONTEXT: Array.from({ length: 3 }, () => ({ tool: "read", args: { scope: "project", path: "big.txt" } })),
  // 讀 4 個小檔再讀一個大檔：清不掉的小結果加上大檔超過上限，較早的內容換成摘要（ADR-0369）
  E2E_SEQ_SMALL_READS: [
    ...[1, 2, 3, 4].map((n) => ({ tool: "read", args: { scope: "project", path: `small${n}.txt` } })),
    { tool: "read", args: { scope: "project", path: "big.txt" } },
  ],
};

/** 這一輪要連續叫的工具；`:step` 時每個工具結果回來後先扣住那次呼叫，等 releaseModel。 */
export function toolSequenceIn(text: string): { steps: { tool: string; args: string }[]; holdEachStep: boolean } | null {
  const match = text.match(/(E2E_SEQ_[A-Z_]+):(\S+)/);
  const steps = match && TOOL_SEQUENCES[match[1]];
  if (!steps) return null;
  return { steps: steps.map((step) => ({ tool: step.tool, args: JSON.stringify(step.args) })), holdEachStep: match[2] === "step" };
}

/** 使用者訊息裡的標記對應到的工具呼叫；沒有標記回 null。 */
export function toolRequestIn(text: string): { tool: string; args: string } | null {
  const match = text.match(/(E2E_CALL_[A-Z_]+):(\S+)/);
  const request = match && TOOL_REQUESTS[match[1]];
  return request ? { tool: request.tool, args: JSON.stringify(request.args(match[2])) } : null;
}

/** 假模型看到就叫 write 工具，寫這個檔名。 */
export function writeRequest(fileName: string): string {
  return `E2E_CALL_WRITE:${fileName} 請寫一個檔案`;
}

/** 假模型看到就叫 write 工具，寫進對話綁的專案。 */
export function projectWriteRequest(fileName: string): string {
  return `E2E_CALL_PROJECTWRITE:${fileName} 請改專案裡的檔`;
}

/** 假模型看到就叫 local_terminal，在使用者電腦上這個開放的資料夾裡跑程式。 */
export function localRunRequest(folder: string): string {
  return `E2E_CALL_LOCAL_RUN:${folder} 請在我的電腦上跑一個程式`;
}

/** 假模型看到就叫 local_files，讀使用者電腦上的這個檔。 */
export function localReadRequest(place: string): string {
  return `E2E_CALL_LOCAL_READ:${place} 請看我電腦上的檔案`;
}

/** 和 writeRequest 一樣叫 write，但參數多塞數字鍵與 _ctx（審批卡要收成最後一列）。 */
export function paddedWriteRequest(fileName: string): string {
  return `E2E_CALL_PADDED_WRITE:${fileName} 請寫一個檔案`;
}

/** 假模型看到就叫 execute_command，指令把輸出寫進檔案（Auto 下只有人能核准）。 */
export function dynamicCommandRequest(fileName: string): string {
  return `E2E_CALL_DYNAMIC_COMMAND:${fileName} 請把結果存成檔案`;
}

/** 假模型看到就叫 execute_command，把建資料夾與列檔案串在同一條。 */
export function chainedCommandRequest(folder: string): string {
  return `E2E_CALL_CHAINED_COMMAND:${folder} 請建一個資料夾再看看裡面`;
}

export function readRequest(fileName: string): string {
  return `E2E_CALL_READ:${fileName} 請讀這個檔案`;
}

/** 假模型看到就叫 read 工具，讀對話綁的專案裡的檔。 */
export function projectReadRequest(fileName: string): string {
  return `E2E_CALL_PROJECTREAD:${fileName} 請看這個檔案`;
}

export function fetchRequest(url: string): string {
  return `E2E_CALL_FETCH:${url} 請讀這個網頁`;
}

export function fetchMadeUpRequest(word: string): string {
  return `E2E_CALL_FETCH_MADE_UP:${word} 請讀網頁`;
}

export function longCommandRequest(word: string): string {
  return `E2E_CALL_LONG_COMMAND:${word} 請跑一條很久的指令`;
}

export function shortCommandRequest(word: string): string {
  return `E2E_CALL_SHORT_COMMAND:${word} 請在背景跑一條很快結束的指令`;
}

/** 假模型看到就叫 memory_tools，用這個編號讀一則舊訊息。 */
export function readOldMessageRequest(messageRef: string): string {
  return `E2E_CALL_READ_OLD_MESSAGE:${messageRef} 請讀這一則`;
}

export function badWriteRequest(fileName: string): string {
  return `E2E_CALL_BAD_WRITE:${fileName} 請寫一個檔案`;
}

// 審批卡畫看不見的字用的括號，和 ToukaProxy/src/utils/card_text.py 的 MARK_OPEN、MARK_CLOSE 同樣的字
const CARD_MARK_OPEN = String.fromCodePoint(0x27e8);
const CARD_MARK_CLOSE = String.fromCodePoint(0x27e9);
// 不換行空格、零寬空格、右到左覆寫。原始碼裡一律用碼位寫，不放看不見的字
export const HIDDEN_PATH_CODES = [0xa0, 0x200b, 0x202e];
const FORM_FEED = String.fromCodePoint(0x0c);

/** 卡上看到的記號，例如 ⟨U+200B⟩。 */
export function cardMarker(code: number): string {
  return `${CARD_MARK_OPEN}U+${code.toString(16).toUpperCase().padStart(4, "0")}${CARD_MARK_CLOSE}`;
}

/** 檔名後面依序接每個看不見的字和一個數字：name + 不換行空格 + "0" + 零寬空格 + "1" + 右到左覆寫 + "2.txt"。 */
export function hiddenCharsPath(name: string): string {
  return `${name}${HIDDEN_PATH_CODES.map((code, i) => `${String.fromCodePoint(code)}${i}`).join("")}.txt`;
}

/** 卡上應該看到的路徑：每個看不見的字換成記號。 */
export function hiddenCharsPathOnCard(name: string): string {
  return `${name}${HIDDEN_PATH_CODES.map((code, i) => `${cardMarker(code)}${i}`).join("")}.txt`;
}

export function unshowablePath(name: string): string {
  return `${name}${FORM_FEED}x.txt`;
}

/** 假模型叫 write，路徑夾著看不見的字（卡上畫成記號）。 */
export function hiddenWriteRequest(name: string): string {
  return `E2E_CALL_HIDDEN_WRITE:${name} 請寫一個檔案`;
}

/** 假模型叫 write，路徑夾著換頁字元（卡片畫不出來，直接拒絕）。 */
export function unshowableWriteRequest(name: string): string {
  return `E2E_CALL_UNSHOWABLE_WRITE:${name} 請寫一個檔案`;
}

// 其他核准畫面（ADR-0347）。原始碼裡一律用碼位寫，不放看不見的字
const ZERO_WIDTH_SPACE = String.fromCodePoint(0x200b);
const RIGHT_TO_LEFT_OVERRIDE = String.fromCodePoint(0x202e);
const NO_BREAK_SPACE = String.fromCodePoint(0xa0);
// 使用者訊息帶這句時，假審查員回「轉給人」，理由夾著零寬空格與右到左覆寫
export const REVIEW_ESCALATE_REQUEST = "實際驗證：請審查員轉給人";
export const REVIEWER_ESCALATE_REASON = `實際驗證：轉給人${ZERO_WIDTH_SPACE}看${RIGHT_TO_LEFT_OVERRIDE}一下`;
export const REVIEWER_ESCALATE_REASON_ON_CARD = `實際驗證：轉給人${cardMarker(0x200b)}看${cardMarker(0x202e)}一下`;
export const REVIEWER_ESCALATE_CODES = [0x200b, 0x202e];

// 技能安裝視窗：沙盒 config 放的技能市場，和 ToukaProxy/src/tools/builtin/system.py 的 MARKET_FILENAME 同一個檔名
export const MARKET_FILENAME = "skill_market.json";
export const MARKET_SKILL_SHOWN = "e2e-market-shown";
export const MARKET_SKILL_UNSHOWABLE = "e2e-market-unshowable";
export const MARKET_HIDDEN_CODES = [0xa0, 0x200b];
export const SKILL_MARKET = {
  skills: {
    [MARKET_SKILL_SHOWN]: {
      name: `實際驗證工具${NO_BREAK_SPACE}甲`,
      description: "實際驗證",
      mcp_config: { command: "npx", args: ["-y", `pkg${ZERO_WIDTH_SPACE}x`, "My Tool"] },
      permissions: [],
      env_requirements: [],
    },
    [MARKET_SKILL_UNSHOWABLE]: {
      name: "實際驗證畫不出來",
      description: "實際驗證",
      mcp_config: { command: "npx", args: [`a${FORM_FEED}b`] },
      permissions: [],
      env_requirements: [],
    },
  },
};
// 視窗上看到的：名稱裡的不換行空格、參數裡的零寬空格變記號，參數裡的空白也畫出來（看得出分界）
export const MARKET_NAME_ON_WINDOW = `實際驗證工具${cardMarker(0xa0)}甲`;
export const MARKET_COMMAND_ON_WINDOW = `npx -y pkg${cardMarker(0x200b)}x My${cardMarker(0x20)}Tool`;

/** 假模型叫 request_skill_install 安裝市場裡的這一項。 */
export function skillInstallRequest(skillId: string): string {
  return `E2E_CALL_SKILL_INSTALL:${skillId} 請安裝這個技能`;
}

/** 假模型提案一個自己的工具，再寫好送審兩次（第一次沒有套件，第二次有）。 */
export function evolveRequest(): string {
  return "E2E_SEQ_EVOLVE:go 請自己寫一個工具";
}

export function askRequest(kind: "question" | "typed" = "question"): string {
  return `E2E_CALL_ASK:${kind} 請問我問題`;
}

export function expiringAskRequest(): string {
  return "E2E_CALL_EXPIRINGASK:question 請問我問題";
}

export function subagentRequest(): string {
  return "E2E_CALL_SUBAGENT:go 請派子代理";
}

/** 同一輪連派 4 次子代理，審查員每次都轉人（ADR-0355 熔斷卡）。 */
export function reviewBreakerRequest(): string {
  return `E2E_SEQ_REVIEW_BREAKER:go 請連派四次子代理 ${REVIEW_ESCALATE_REQUEST}`;
}

/**
 * 目標後面帶扣住的觸發字：子代理自己的第一次模型呼叫被扣住，等 releaseModel。主代理那邊只有工具參數
 * 帶到這段字，最後一則不是 user，不會被扣。
 */
function subagentHoldGoal(tag: string): string {
  return `${SUBAGENT_HOLD_GOAL}${tag} ${MODEL_HOLD_REQUEST}`;
}

export function subagentHoldRequest(tag: string): string {
  return `E2E_CALL_SUBAGENT_HOLD:${tag} 請派子代理`;
}

/** 同一輪連派 9 個扣住的子代理：多的那個要排隊（ADR-0391）。 */
export function subagentQueueRequest(): string {
  return "E2E_SEQ_SUBAGENT_QUEUE:go 請連派九個子代理";
}

/** 主代理派子代理；子代理的任務是寫專案裡的這個檔（假模型取目標裡的標記），開頭先被扣住。 */
export function subagentProjectWriteRequest(fileName: string): string {
  return `E2E_CALL_SUBAGENT_PROJECTWRITE:${fileName} 請派子代理改專案裡的檔`;
}

export function missionRequest(): string {
  return "E2E_CALL_MISSION:go 請建立任務";
}

export function taskRequest(status: "DOING" | "DONE", taskId: string): string {
  return `E2E_CALL_TASK_${status}:${taskId} 請更新任務`;
}

export function taskRunRequest(step: boolean): string {
  return `E2E_SEQ_TASK_RUN:${step ? "step" : "go"} 請照清單做`;
}

export function taskFinishRequest(): string {
  return "E2E_SEQ_TASK_ALL:go 請把清單做完";
}

export function taskEditRequest(kind: "ADD" | "EDIT" | "REMOVE", taskId: string): string {
  return `E2E_CALL_TASK_${kind}:${taskId} 請改清單`;
}

export function mcpRequest(): string {
  return "E2E_CALL_MCP:go 請用 MCP 工具";
}

// 假模型看到就不回答：回 400（內容帶金鑰，要被遮掉），或回 200 但內容不是 JSON。
export const MODEL_400_REQUEST = "E2E_MODEL_400 這則會失敗";
export const MODEL_BAD_JSON_REQUEST = "E2E_MODEL_BAD_JSON 這則會失敗";
export const MODEL_NO_REPLY_REQUEST = "E2E_MODEL_NO_REPLY 這則會失敗";
export const MODEL_EMPTY_REPLY_REQUEST = "E2E_MODEL_EMPTY_REPLY 這則會失敗";
// 假模型寫到輸出上限就停（finish_reason: length，ADR-0372）。Touka 會自動請它接著寫（ADR-0373）：
// 第一種每次都寫滿，接完 3 次還是沒寫完；第二種接一次就寫完。
export const MODEL_LENGTH_REQUEST = "E2E_MODEL_LENGTH 請寫很長";
export const MODEL_LENGTH_ONCE_REQUEST = "E2E_MODEL_ONCE_LENGTH 請寫一篇";
export const CONTINUE_NOTE_START = "（系統）你的回覆寫到一次能輸出的上限被切斷了。";
export const FAKE_CUT_REPLY = "假模型的回覆：寫到一半就";
export const FAKE_REST_REPLY = "接上來，寫完了。";
/** 假模型第一次回 429、請你等這麼多秒，再問就照常回（ADR-0373）。 */
export function busyRequest(retryAfterSeconds: number): string {
  return `E2E_MODEL_BUSY:${retryAfterSeconds} 忙線之後再回`;
}
// 串流叫工具的那一輪先寫的字（chat-readability A2：畫面照順序把工具放在這段字和後面的回覆之間）
export const FAKE_BEFORE_TOOL_TEXT = "假模型：先用工具看一下。";
// 假模型看到就回一個成品（artifact-feedback）：React 計數器開頭照一般寫法 import React，
// 驗框裡的 require 交得出 React；HTML 那個拿來看成品區的順序與較舊／較新。
export const ARTIFACT_REACT_REQUEST = "E2E_ARTIFACT_REACT 給我計數器";
export const ARTIFACT_HTML_REQUEST = "E2E_ARTIFACT_HTML 給我網頁";
export const ARTIFACT_REACT_BUTTON = "計數器按了";
export const ARTIFACT_HTML_TEXT = "這是網頁成品";
// 預覽結果給靈魂看（ADR-0339）：一則回覆裡五種會出問題的成品，下一輪送給模型時要看得到
export const ARTIFACT_CHECKS_REQUEST = "E2E_ARTIFACT_CHECKS 給我五個成品";
export const ARTIFACT_BOOM = "E2E_BOOM 網頁丟錯";
export const ARTIFACT_BLOCKED_HOST = "cdn.example.com";
// 成品區裡的小遊戲（彩排前，game-preview-e2e）：照靈魂多半會寫的完整文件形狀；每次載入一個 run 偵測重掛；
// 鍵盤掛在 window、一載入就收（不等點擊），keydown 裡直接改狀態；畫布每格把格數畫上去；頁面比框高很多，
// 量得出捲了多少。不用 eval、字串 setTimeout、Worker（離線規則沒開）。
export const ARTIFACT_GAME_REQUEST = "E2E_ARTIFACT_GAME 給我小遊戲";
// ADR-0348：成品用 window.toukaChat 聽對話狀態，回覆結尾寫情緒標籤
export const CHAT_SIGNAL_REQUEST = "E2E_CHAT_SIGNAL 給我看得到狀態的成品";
export const CHAT_SIGNAL_SHY_REQUEST = "E2E_CHAT_SIGNAL_SHY 再一則";
export const CHAT_SIGNAL_ELEMENT = "chat-signal";
// ADR-0348 修訂 B2：點得到的成品。按鈕呼叫 touch；載入就開著「自動」（每秒自己點臉、搶焦點再點身體，
// 用 stopAuto／startAuto 停開，不算真人操作）；一回到待機就自己點臉（回完補點）；框裡按 b 時先把焦點彈回上層
// （彈回後 `document.hasFocus()` 寫進 #bounced）再搶回來、再點臉，按其他鍵直接點臉。
export const CHAT_TOUCH_REQUEST = "E2E_CHAT_TOUCH 給我點得到的成品";
export const CHAT_TOUCH_HEAD = "touch-head";
export const CHAT_TOUCH_HAND = "touch-hand";
export const CHAT_TOUCH_BOUNCED = "bounced";
const ARTIFACT_GAME_HTML = [
  "<!DOCTYPE html>",
  "<html><head><meta charset=\"utf-8\"><title>E2E 小遊戲</title>",
  "<style>#game{display:block;background:#111}#tall{height:4000px}</style>",
  "</head><body>",
  "<p id=\"hint\">點一下畫面開始</p>",
  "<p id=\"run\"></p>",
  "<p id=\"state\">x=0 jumps=0 keys=0</p>",
  "<p id=\"frames\">frames=0</p>",
  "<canvas id=\"game\" width=\"200\" height=\"120\"></canvas>",
  "<div id=\"tall\"></div>",
  "<script>",
  "(function () {",
  "  var run = String(Math.floor(Math.random() * 1e9));",
  "  document.getElementById(\"run\").textContent = \"run=\" + run;",
  "  var x = 0, jumps = 0, keys = 0, frames = 0;",
  "  var state = document.getElementById(\"state\");",
  "  window.addEventListener(\"keydown\", function (e) {",
  "    keys += 1;",
  "    if (e.key === \"ArrowRight\") { x += 1; e.preventDefault(); }",
  "    else if (e.key === \"ArrowLeft\") { x -= 1; e.preventDefault(); }",
  "    else if (e.key === \"ArrowUp\" || e.key === \"ArrowDown\") { e.preventDefault(); }",
  "    else if (e.code === \"Space\") { jumps += 1; e.preventDefault(); }",
  "    state.textContent = \"x=\" + x + \" jumps=\" + jumps + \" keys=\" + keys;",
  "  });",
  "  var canvas = document.getElementById(\"game\");",
  "  var ctx = canvas.getContext(\"2d\");",
  "  var counter = document.getElementById(\"frames\");",
  "  function draw() {",
  "    frames += 1;",
  "    ctx.fillStyle = \"#111\";",
  "    ctx.fillRect(0, 0, canvas.width, canvas.height);",
  "    ctx.fillStyle = \"#4c8\";",
  "    ctx.font = \"20px sans-serif\";",
  "    ctx.fillText(String(frames), 10, 60);",
  "    counter.textContent = \"frames=\" + frames;",
  "    requestAnimationFrame(draw);",
  "  }",
  "  requestAnimationFrame(draw);",
  "})();",
  "</script>",
  "</body></html>",
].join("\n");
// codeblock-collapse：一則回覆裡一個短的、一個 60 行的程式碼區塊（python 不算成品，成品區不會打開），
// 後面接很多段文字（在區塊底下收起時，下面還有內容）；每行編號補成兩位數，第 1 行的記號不會剛好是第 15 行的開頭
export const CODE_FOLD_REQUEST = "E2E_CODE_FOLD 給我很長的程式";
export const CODE_FOLD_SHORT = 'print("short_block")';
export const codeFoldLine = (n: number) => `print("fold_line_${String(n).padStart(2, "0")}")`;
export const CODE_FOLD_LINES = 60;
export const CODE_FOLD_LONG = Array.from({ length: CODE_FOLD_LINES }, (_, i) => codeFoldLine(i + 1)).join("\n");
const CODE_FOLD_TAIL = Array.from({ length: 30 }, (_, i) => `後面的說明第 ${i + 1} 段。`).join("\n\n");
// 回覆裡的專案圖片（ADR-0392）：檔名有空白的、向量圖、外部網址、不存在的、寫成完整路徑的，一次寫完
export const PICTURES_REQUEST = "E2E_PICTURES 把圖給我看";
export const PICTURES_OUTSIDE = "http://picture.invalid";
const PICTURES_REPLY = [
  "這一輪的三張：", "", "![第三輪](renders/round-3.png)", "", "![有空白](<renders/第 3 輪 大圖.png>)", "", "![標誌](logo.svg)", "",
  `外面的 ![外部](${PICTURES_OUTSIDE}/a.png)，還有沒畫好的 ![還沒畫好](renders/none.png)`, "",
  "寫成完整路徑的 ![寫錯路徑](/app/workspace/project-pictures/logo.svg)",
].join("\n");
// 照請求回固定內容：成品之外也放在這裡（假模型只查這一張）
export const ARTIFACT_REPLIES: ReadonlyArray<readonly [string, string]> = [
  [PICTURES_REQUEST, PICTURES_REPLY],
  [CODE_FOLD_REQUEST, [
    "很長的程式：", "", "```python", CODE_FOLD_SHORT, "```", "", "```python", CODE_FOLD_LONG, "```", "", CODE_FOLD_TAIL,
  ].join("\n")],
  [ARTIFACT_REACT_REQUEST, [
    "計數器：",
    "",
    "```tsx",
    "import React, { useState } from 'react';",
    "",
    "export default function Counter() {",
    "  const [n, setN] = useState(0);",
    `  return <button onClick={() => setN(n + 1)}>${ARTIFACT_REACT_BUTTON} {n} 次</button>;`,
    "}",
    "```",
  ].join("\n")],
  [ARTIFACT_HTML_REQUEST, ["網頁：", "", "```html", `<p>${ARTIFACT_HTML_TEXT}</p>`, "```"].join("\n")],
  [ARTIFACT_CHECKS_REQUEST, [
    "五個會出問題的成品：",
    "",
    "```html",
    `<p>會丟錯</p><script>throw new Error("${ARTIFACT_BOOM}");</script>`,
    "```",
    "",
    "```tsx",
    "import { LineChart } from 'recharts';",
    "export default function Chart() { return <LineChart />; }",
    "```",
    "",
    "```mermaid",
    "graph TD",
    "  A -->",
    "  --> -->",
    "```",
    "",
    "```html",
    `<p>外部資源</p><script src="https://${ARTIFACT_BLOCKED_HOST}/lib.js"></script>`,
    "```",
    "",
    "```html",
    "<p>會跳走</p><script>addEventListener(\"load\",function(){setTimeout(function(){location.href=\"about:blank\";},800);});</script>",
    "```",
  ].join("\n")],
  [ARTIFACT_GAME_REQUEST, ["小遊戲：", "", "```html", ARTIFACT_GAME_HTML, "```"].join("\n")],
  [CHAT_SIGNAL_REQUEST, [
    "看得到對話狀態的成品：",
    "",
    "```html",
    `<p id="${CHAT_SIGNAL_ELEMENT}">none</p>`,
    `<script>toukaChat.onState(function(s){document.getElementById("${CHAT_SIGNAL_ELEMENT}").textContent=s.state+"/"+s.emotion;});</script>`,
    "```",
    "",
    "好了【開心】",
  ].join("\n")],
  [CHAT_SIGNAL_SHY_REQUEST, "好啦【害羞】"],
  [CHAT_TOUCH_REQUEST, [
    "點得到的成品：",
    "",
    "```html",
    `<button id="${CHAT_TOUCH_HEAD}">頭</button><button id="${CHAT_TOUCH_HAND}">手</button><span id="${CHAT_TOUCH_BOUNCED}"></span>`,
    "<script>",
    `document.getElementById("${CHAT_TOUCH_HEAD}").addEventListener("click",function(){toukaChat.touch("hair");});`,
    `document.getElementById("${CHAT_TOUCH_HAND}").addEventListener("click",function(){toukaChat.touch("hand");});`,
    'function tick(){toukaChat.touch("cheek");window.focus();toukaChat.touch("belly");}var auto=setInterval(tick,1000);',
    "window.stopAuto=function(){clearInterval(auto);};window.startAuto=function(){clearInterval(auto);auto=setInterval(tick,1000);};",
    'document.addEventListener("keydown",function(e){if(e.key!=="b"){toukaChat.touch("cheek");return;}parent.focus();'
      + `document.getElementById("${CHAT_TOUCH_BOUNCED}").textContent=String(document.hasFocus());`
      + 'window.focus();setTimeout(function(){toukaChat.touch("cheek");},100);});',
    'toukaChat.onState(function(s){if(s.state==="idle")toukaChat.touch("cheek");});',
    "</script>",
    "```",
  ].join("\n")],
];

// 技能目錄（ADR-0074）：後端向假模型的 `/_raw/<repo>/<commit>/` 要檔，不連 GitHub（`serve_real_backend.py`）。
export const RAW_SKILL_BASE = "pkg";
export const RAW_SKILL_FILES: Record<string, string> = {
  "SKILL.md": "---\nname: e2e-own-skill\ndescription: 這台自己加的技能\n---\n照著做就好。\n",
  LICENSE: "MIT License\n",
  "scripts/run.py": "print('hi')\n",
};

// global-setup 交給測試行程的環境變數（只有沙盒帳號）。
export const ENV_EMAIL = "E2E_REAL_EMAIL";
export const ENV_PASSWORD = "E2E_REAL_PASSWORD";
export const ENV_SANDBOX_ROOT = "E2E_REAL_SANDBOX_ROOT";
export const ENV_HEARTBEAT_TOKEN = "E2E_REAL_HEARTBEAT_TOKEN";
