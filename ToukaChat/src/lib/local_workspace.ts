import type { LocalWorkspaceProgress } from './types';

/** 送給小幫手的那一份設定還沒有結論（ADR-0384）：等人在電腦上按，或正在檢查。 */
export const isUnderWay = ({ state }: Pick<LocalWorkspaceProgress, 'state'>): boolean => state === 'asking' || state === 'checking';
