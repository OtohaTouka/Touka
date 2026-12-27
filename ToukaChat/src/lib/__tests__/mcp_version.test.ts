import { describe, it, expect } from 'vitest';
import {
  buildInstalledEntry,
  computeMcpStatus,
  dropsOldCredentials,
  formatHubDownloads,
  hubEntryConfigKey,
  InstalledMcpConfig,
  McpHubServerView,
} from '../mcp_version';

// F6（ADR-0190）：install 落盤鍵＝後端 derive_server_key(name)（如 'fetch'），
// hub.id 帶前綴（'official-fetch'）永遠對不上 config 鍵 → 徽章恆滅。
// 修法＝以後端投影的 server_key 查表；id 僅作無 server_key 舊 payload 的後備。
const HUB: McpHubServerView = {
  id: 'official-fetch',
  name: 'Fetch',
  server_key: 'fetch',
  description: 'd',
  command: 'uvx',
  args: ['mcp-server-fetch'],
};

// ADR-0192：remote 條目以 url 取代 command/args，比對鍵改看端點。
const REMOTE_HUB: McpHubServerView = {
  id: 'registry-acme/hosted',
  name: 'Acme Hosted',
  server_key: 'acme-hosted',
  description: 'd',
  command: undefined,
  args: [],
  url: 'https://acme.example/mcp',
};

describe('hubEntryConfigKey／buildInstalledEntry（ADR-0192 補齊 ADR-0190 的寫入側）', () => {
  it('安裝寫入鍵＝徽章查表鍵（server_key 優先，id 為舊 payload 後備）', () => {
    expect(hubEntryConfigKey(HUB)).toBe('fetch');
    expect(hubEntryConfigKey({ ...HUB, server_key: undefined })).toBe('official-fetch');
  });

  it('裝完立刻算狀態＝up_to_date（寫入鍵與查表鍵同源的端到端證明）', () => {
    // 這條是本修復的核心迴歸鎖：寫入用 id、查表用 server_key 的舊行為會讓
    // 剛安裝完的條目仍顯示「未安裝」。
    const cfg: InstalledMcpConfig = {
      [hubEntryConfigKey(HUB)]: buildInstalledEntry(HUB, {}, undefined),
    };
    expect(computeMcpStatus(HUB, cfg)).toBe('up_to_date');
  });

  const KEYED = { command: 'uvx', args: ['mcp-server-fetch'], env: { OLD: 'keep', DUP: 'stale' } };

  it('後端說可以沿用時：保留既有 env、僅以新輸入覆蓋同名鍵', () => {
    const ours = { ...HUB, keeps_credentials: true };
    expect(buildInstalledEntry(ours, { DUP: 'fresh' }, KEYED).env).toEqual({ OLD: 'keep', DUP: 'fresh' });
    expect(dropsOldCredentials(ours, { fetch: KEYED })).toBeNull();
  });

  it('只換參數（升版）：精選條目照舊帶金鑰', () => {
    const upgraded = { ...HUB, keeps_credentials: true, args: ['mcp-server-fetch==2.0.0'] };
    expect(buildInstalledEntry(upgraded, {}, KEYED).env).toEqual(KEYED.env);
    expect(dropsOldCredentials(upgraded, { fetch: KEYED })).toBeNull();
  });

  const MOVED: [string, McpHubServerView, InstalledMcpConfig[string]][] = [
    ['換了網址', REMOTE_HUB, { url: 'https://old.example/mcp', env: KEYED.env }],
    ['本機換遠端', REMOTE_HUB, KEYED],
    ['遠端換本機', HUB, { url: 'https://old.example/mcp', env: KEYED.env }],
  ];
  // ADR-0361 決定 14 修訂
  it.each(MOVED)('%s：精選條目也不帶舊金鑰，工具限制與停用仍帶', (_name, server, old) => {
    const ours = { ...server, keeps_credentials: true };
    const installed = { ...old, enabled: false, enabled_tools: ['only_this'] };
    const entry = buildInstalledEntry(ours, { DUP: 'fresh' }, installed);
    expect(entry.env).toEqual({ DUP: 'fresh' });
    expect(entry.enabled).toBe(false);
    expect(entry.enabled_tools).toEqual(['only_this']);
    expect(buildInstalledEntry(ours, {}, installed).env).toBeUndefined();
    const config = { [hubEntryConfigKey(ours)]: installed };
    expect(dropsOldCredentials(ours, config)).toBe('moved');
    // 社群條目也換了位置時，說的是位置換了
    expect(dropsOldCredentials(server, config)).toBe('moved');
  });

  it('同一個端點只差寫法、或舊的沒有金鑰：不提示', () => {
    const ours = { ...REMOTE_HUB, keeps_credentials: true };
    const same = { url: 'https://ACME.example/mcp/', env: { K: 'v' } };
    expect(buildInstalledEntry(ours, {}, same).env).toEqual({ K: 'v' });
    expect(dropsOldCredentials(ours, { 'acme-hosted': same })).toBeNull();
    const noKeys = { url: 'https://old.example/mcp' };
    expect(dropsOldCredentials(ours, { 'acme-hosted': noKeys })).toBeNull();
  });

  it.each([false, undefined])('後端沒說可以沿用（%s）：舊金鑰一個都不帶，要提示重填（ADR-0361 修訂）', (keeps) => {
    const theirs = { ...HUB, keeps_credentials: keeps };
    expect(buildInstalledEntry(theirs, { DUP: 'fresh' }, KEYED).env).toEqual({ DUP: 'fresh' });
    expect(buildInstalledEntry(theirs, {}, KEYED).env).toBeUndefined();
    expect(dropsOldCredentials(theirs, { fetch: KEYED })).toBe('community');
    expect(dropsOldCredentials(theirs, { other: KEYED })).toBeNull();
    expect(dropsOldCredentials(theirs, { fetch: { command: 'uvx', env: {} } })).toBeNull();
    expect(dropsOldCredentials(null, { fetch: KEYED })).toBeNull();
  });

  it.each([HUB, REMOTE_HUB])('更新不會把停用的打開；第一次安裝是啟用的', (server) => {
    expect(buildInstalledEntry(server, {}, { command: 'x', enabled: false }).enabled).toBe(false);
    expect(buildInstalledEntry(server, {}, { command: 'x', enabled: true }).enabled).toBe(true);
    expect(buildInstalledEntry(server, {}, { command: 'x' }).enabled).toBe(true);
    expect(buildInstalledEntry(server, {}, undefined).enabled).toBe(true);
  });

  it('remote 條目寫 url＋header 模板，不寫 command', () => {
    const entry = buildInstalledEntry(REMOTE_HUB, { MCP_AUTHORIZATION: 'Bearer x' }, undefined);
    expect(entry.url).toBe('https://acme.example/mcp');
    expect(entry.command).toBeUndefined();
    expect(entry.env).toEqual({ MCP_AUTHORIZATION: 'Bearer x' });
  });

  it('Hub「更新設定」不得抹掉工具治理政策（ADR-0195 軸 A）', () => {
    // 前端 Hub 安裝**不打 /hub/install**，是客戶端組完條目後走 /ui/config；
    // 本函式重建整個條目，不帶回＝按一次「更新」就把 create_refund 重新打開。
    const existing = {
      command: 'uvx',
      args: ['mcp-server-fetch'],
      enabled_tools: ['fetch'],
      disabled_tools: ['dangerous_fetch'],
    };
    const entry = buildInstalledEntry(HUB, {}, existing);
    expect(entry.enabled_tools).toEqual(['fetch']);
    expect(entry.disabled_tools).toEqual(['dangerous_fetch']);
  });

  it('勾掉一個工具不得讓條目顯示成「可更新」（治理欄位不進 recipe 比對）', () => {
    const cfg: InstalledMcpConfig = {
      [hubEntryConfigKey(HUB)]: {
        ...buildInstalledEntry(HUB, {}, undefined),
        enabled_tools: ['fetch'],
      },
    };
    expect(computeMcpStatus(HUB, cfg)).toBe('up_to_date');
  });
});

describe('computeMcpStatus — remote 條目（ADR-0192）', () => {
  it('已裝且端點一致 → up_to_date', () => {
    const cfg: InstalledMcpConfig = {
      'acme-hosted': { url: 'https://acme.example/mcp' },
    };
    expect(computeMcpStatus(REMOTE_HUB, cfg)).toBe('up_to_date');
  });

  it('策展換了端點 → update_available（remote 無版本號，端點就是配方）', () => {
    const cfg: InstalledMcpConfig = {
      'acme-hosted': { url: 'https://old.example/mcp' },
    };
    expect(computeMcpStatus(REMOTE_HUB, cfg)).toBe('update_available');
  });

  it('未安裝 → not_installed', () => {
    expect(computeMcpStatus(REMOTE_HUB, {})).toBe('not_installed');
  });
});

describe('computeMcpStatus（真實形狀：config 鍵＝derive_server_key(name)，非 hub.id）', () => {
  it('未安裝 → not_installed', () => {
    expect(computeMcpStatus(HUB, {})).toBe('not_installed');
  });

  it('已裝（鍵=server_key）且 command+args 一致 → up_to_date', () => {
    const cfg: InstalledMcpConfig = {
      fetch: { command: 'uvx', args: ['mcp-server-fetch'] },
    };
    expect(computeMcpStatus(HUB, cfg)).toBe('up_to_date');
  });

  it('已裝但 args 不同 → update_available', () => {
    const cfg: InstalledMcpConfig = {
      fetch: { command: 'uvx', args: ['mcp-server-fetch@0.1'] },
    };
    expect(computeMcpStatus(HUB, cfg)).toBe('update_available');
  });

  it('已裝但 command 不同 → update_available', () => {
    const cfg: InstalledMcpConfig = {
      fetch: { command: 'npx', args: ['mcp-server-fetch'] },
    };
    expect(computeMcpStatus(HUB, cfg)).toBe('update_available');
  });

  it('無 server_key 的舊 payload → 後備以 id 查表（維持相容、不誤報未裝）', () => {
    const legacy: McpHubServerView = { ...HUB, server_key: undefined };
    const cfg: InstalledMcpConfig = {
      'official-fetch': { command: 'uvx', args: ['mcp-server-fetch'] },
    };
    expect(computeMcpStatus(legacy, cfg)).toBe('up_to_date');
  });
});

describe('computeMcpStatus 哨兵位通配（install 落盤＝解析後絕對路徑，ADR-0186）', () => {
  const FS_HUB: McpHubServerView = {
    id: 'official-filesystem',
    name: 'Filesystem',
    server_key: 'filesystem',
    description: 'd',
    command: 'npx',
    args: ['-y', '@modelcontextprotocol/server-filesystem', '@TOUKA_APPDATA@'],
  };

  it('哨兵位對到已解析絕對路徑 → up_to_date（不得假陽性「可更新」）', () => {
    const cfg: InstalledMcpConfig = {
      filesystem: {
        command: 'npx',
        args: ['-y', '@modelcontextprotocol/server-filesystem', 'C:\\Users\\x\\app_data'],
      },
    };
    expect(computeMcpStatus(FS_HUB, cfg)).toBe('up_to_date');
  });

  it('非哨兵位漂移仍 → update_available（通配僅限哨兵位）', () => {
    const cfg: InstalledMcpConfig = {
      filesystem: {
        command: 'npx',
        args: ['-y', '@modelcontextprotocol/server-filesystem@0.1', 'C:\\Users\\x\\app_data'],
      },
    };
    expect(computeMcpStatus(FS_HUB, cfg)).toBe('update_available');
  });

  it('引數長度不符（哨兵位整個缺席）→ update_available', () => {
    const cfg: InstalledMcpConfig = {
      filesystem: { command: 'npx', args: ['-y', '@modelcontextprotocol/server-filesystem'] },
    };
    expect(computeMcpStatus(FS_HUB, cfg)).toBe('update_available');
  });
});

describe('formatHubDownloads（npm 下載量誠實顯示）', () => {
  it('無數據（undefined/null）→「精選」，不偽造數字', () => {
    expect(formatHubDownloads(undefined)).toBe('精選');
    expect(formatHubDownloads(null)).toBe('精選');
  });

  it('真 0 → 顯示 "0"（誠實呈現 API 回傳的零）', () => {
    expect(formatHubDownloads(0)).toBe('0');
  });

  it('正數 → 千分位縮寫', () => {
    expect(formatHubDownloads(1234)).toBe('1.2k');
    expect(formatHubDownloads(50000)).toBe('50.0k');
  });
});
