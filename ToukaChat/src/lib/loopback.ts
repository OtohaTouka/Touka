/** 後端 CSRF 信任清單有的兩種本機寫法（`ToukaProxy/src/utils/csrf_guard.py`）。 */
export const CSRF_LOOPBACK_HOSTS = ["localhost", "127.0.0.1"] as const;

/** 指向這台電腦的主機名寫法（`URL.hostname` 的樣子，IPv6 帶方括號）。 */
export const LOOPBACK_HOSTS: ReadonlySet<string> = new Set([...CSRF_LOOPBACK_HOSTS, "[::1]"]);
