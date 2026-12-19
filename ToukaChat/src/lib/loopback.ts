/** 網頁換成後端本機名字時互換的兩種寫法；後端的網頁來源名單（`ToukaProxy/src/utils/ui_origin.py`）另外也信任 `[::1]`。 */
export const CSRF_LOOPBACK_HOSTS = ["localhost", "127.0.0.1"] as const;

/** 指向這台電腦的主機名寫法（`URL.hostname` 的樣子，IPv6 帶方括號）。 */
export const LOOPBACK_HOSTS: ReadonlySet<string> = new Set([...CSRF_LOOPBACK_HOSTS, "[::1]"]);
