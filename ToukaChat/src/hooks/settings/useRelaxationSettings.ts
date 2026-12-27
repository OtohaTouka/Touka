import { useCallback } from 'react';
import type { AutonomyConfig } from '@/lib/types';

type Relaxations = NonNullable<AutonomyConfig['relaxations']>;
export type RelaxationKey = keyof Relaxations;

/**
 * 放寬類的開關（第二批 C 段，ADR-0370）：值寫進安全設定頁共用的 autonomy 設定，經 /v1/autonomy 一起
 * 儲存。只有人類管理員能改（後端擋）；GET 給的是實際生效的值（讀不到或寫壞時全關）。
 */
export function useRelaxationSettings(
  autonomyConfig: AutonomyConfig | null,
  setAutonomyConfig: (config: AutonomyConfig | null) => void,
) {
  const relaxations = autonomyConfig?.relaxations;

  const setRelaxation = useCallback((key: RelaxationKey, on: boolean) => {
    if (!autonomyConfig?.relaxations) return;
    setAutonomyConfig({ ...autonomyConfig, relaxations: { ...autonomyConfig.relaxations, [key]: on } });
  }, [autonomyConfig, setAutonomyConfig]);

  return {
    editable: !!relaxations,
    isOn: (key: RelaxationKey) => relaxations?.[key] === true,
    setRelaxation,
  };
}
