import { fetchTouka, getActiveProxyUrl } from '@/lib/connections';
import type { LocalFolderPage } from '@/lib/types';
import { useLocalBridgeRead, type LocalBridgeRead } from './useLocalBridgeRead';

export type LocalHelperFolders = LocalBridgeRead<LocalFolderPage>;

const requestFolders = (signal: AbortSignal) => fetchTouka(getActiveProxyUrl(), '/v1/local-bridge/folders', { signal });

/** 小幫手回報的開放名單（ADR-0330），加上每個資料夾給哪些靈魂用（ADR-0375）；拿掉或改成只能讀之後換 ``refresh`` 就馬上重讀。 */
export function useLocalHelperFolders(enabled: boolean, refresh = 0): LocalHelperFolders {
    return useLocalBridgeRead<LocalFolderPage>(requestFolders, enabled, refresh);
}
