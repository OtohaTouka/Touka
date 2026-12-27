import { execFileSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { ENV_SANDBOX_ROOT } from "./constants";

/**
 * 在沙盒裡建 git repo（實際驗證用；ADR-0341）。不讀開發機的 git 設定（全域設定指到沙盒裡的空檔、
 * 不讀系統設定），hook 指到空資料夾、不簽章；會改 repo 位置的 GIT_* 環境變數清掉。
 */
export class SandboxRepo {
  readonly root: string;
  private readonly env: NodeJS.ProcessEnv;
  private readonly settings: string[];

  constructor(folder: string) {
    const sandboxRoot = process.env[ENV_SANDBOX_ROOT];
    if (!sandboxRoot) throw new Error(`${ENV_SANDBOX_ROOT} is not set`);
    this.root = path.join(sandboxRoot, folder);
    const home = path.join(sandboxRoot, `${folder}-git-home`);
    const hooks = path.join(home, "no-hooks");
    fs.mkdirSync(hooks, { recursive: true });
    fs.mkdirSync(this.root, { recursive: true });
    const empty = path.join(home, "empty.gitconfig");
    fs.writeFileSync(empty, "");
    const env = { ...process.env };
    for (const key of Object.keys(env)) if (key.startsWith("GIT_")) delete env[key];
    this.env = { ...env, GIT_CONFIG_NOSYSTEM: "1", GIT_CONFIG_GLOBAL: empty, HOME: home, XDG_CONFIG_HOME: home };
    this.settings = [
      `core.hooksPath=${hooks}`, "core.fsmonitor=false", "core.autocrlf=false", "commit.gpgSign=false",
      "init.defaultBranch=main", "init.templateDir=", "user.name=e2e", "user.email=e2e@touka.invalid",
    ];
  }

  git(...args: string[]): string {
    const options = this.settings.flatMap((setting) => ["-c", setting]);
    return execFileSync("git", ["-C", this.root, ...options, ...args], { env: this.env, encoding: "utf8" });
  }

  /** 測試結束時呼叫：Windows 上 git 的物件檔是唯讀的，不改回可寫，沙盒清理刪不掉。 */
  release(): void {
    for (const entry of fs.readdirSync(this.root, { recursive: true, withFileTypes: true })) {
      if (entry.isFile()) fs.chmodSync(path.join(entry.parentPath, entry.name), 0o666);
    }
  }

  write(name: string, text: string): void {
    const file = path.join(this.root, name);
    fs.mkdirSync(path.dirname(file), { recursive: true });
    fs.writeFileSync(file, text);
  }
}
