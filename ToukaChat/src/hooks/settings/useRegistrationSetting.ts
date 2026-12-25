import { useState } from 'react';
import { toast } from 'sonner';
import { fetchTouka, getActiveProxyUrl } from '@/lib/connections';
import { errorMsg, getErrorMessage, logSSOTError } from '@/lib/error_handler';
import { useSystemStatus } from '@/lib/SystemStatusContext';

/** 能不能自己註冊帳號（ADR-0381）。現在的值在 /v1/health；`open` 是 undefined＝還不知道，或後端是舊版。 */
export function useRegistrationSetting() {
    const { status, checkStatus } = useSystemStatus();
    // 剛存的值：重讀 /v1/health 的空檔不要閃回舊的
    const [saved, setSaved] = useState<boolean>();
    const [isSaving, setIsSaving] = useState(false);

    const save = async (open: boolean) => {
        setIsSaving(true);
        try {
            const res = await fetchTouka(getActiveProxyUrl(), '/v1/admin/registration', {
                method: 'PUT',
                body: JSON.stringify({ open }),
            });
            if (res.ok) {
                setSaved(open);
                void checkStatus();
            } else {
                toast.error(await getErrorMessage(await res.json().catch(() => ({})), 'SYSTEM_ERROR'));
            }
        } catch (err) {
            logSSOTError(err, 'useRegistrationSetting:save');
            toast.error(errorMsg('SYSTEM_ERROR'));
        } finally {
            setIsSaving(false);
        }
    };

    return { open: saved ?? status.registrationOpen, isSaving, save };
}
