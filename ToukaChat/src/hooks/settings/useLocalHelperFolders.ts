import { fetchTouka, getActiveProxyUrl } from '@/lib/connections';
import { isUnderWay } from '@/lib/local_workspace';
import type { LocalFolderPage } from '@/lib/types';
import { useLocalBridgeRead, type LocalBridgeRead } from './useLocalBridgeRead';

export type LocalHelperFolders = LocalBridgeRead<LocalFolderPage>;

const requestFolders = (signal: AbortSignal) => fetchTouka(getActiveProxyUrl(), '/v1/local-bridge/folders', { signal });

/** 有人送了工作區設定、還沒有結論：看得勤一點（ADR-0398）。 */
const hurry = ({ workspace }: LocalFolderPage) => !!workspace && isUnderWay(workspace);

/** 小幫手回報的開放名單（ADR-0330），加上每個資料夾給哪些靈魂用（ADR-0376）；改了之後換 ``refresh`` 就馬上重讀。 */
export function useLocalHelperFolders(enabled: boolean, refresh = 0): LocalHelperFolders {
    return useLocalBridgeRead<LocalFolderPage>(requestFolders, enabled, refresh, hurry);
}
