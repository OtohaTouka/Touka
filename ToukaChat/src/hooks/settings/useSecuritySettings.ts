import { useState, useCallback, useRef } from 'react';
import { PermissionConfig, AutonomyConfig, IdentityMap, AgentIdentity } from '@/lib/types';
import { getActiveProxyUrl, fetchTouka } from '@/lib/connections';
import { logSSOTError, errorMsg } from '@/lib/error_handler';
import { toast } from 'sonner';
import { useTranslation } from 'react-i18next';

export function useSecuritySettings() {
    const { t } = useTranslation();
    const [permissions, setPermissions] = useState<PermissionConfig | null>(null);
    const [identityMap, setIdentityMap] = useState<IdentityMap | null>(null);
    const [allAgents, setAllAgents] = useState<AgentIdentity[]>([]);
    const [autonomyConfig, setAutonomyConfig] = useState<AutonomyConfig | null>(null);
    // 後端最後給的（或存成功的）放寬開關：打開的只在和它不同時才送，早先開著的分頁才不會把別處關掉的又打開；
    // 畫面上關著的每次都送（只會變嚴）：別處打開了，在這裡按儲存就真的關掉
    const knownRelaxations = useRef<Partial<NonNullable<AutonomyConfig['relaxations']>> | undefined>(undefined);

    const [isSavingPermissions, setIsSavingPermissions] = useState(false);
    const [isSavingIdentity, setIsSavingIdentity] = useState(false);
    const [isSavingAutonomy, setIsSavingAutonomy] = useState(false);

    const fetchSecurityData = useCallback(async () => {
        const proxyUrl = getActiveProxyUrl();
        try {
            const [permsRes, identRes, agentsRes, autoRes] = await Promise.allSettled([
                fetchTouka(proxyUrl, "/v1/permissions"),
                fetchTouka(proxyUrl, "/v1/identity"),
                fetchTouka(proxyUrl, "/v1/identity/agents"),
                fetchTouka(proxyUrl, "/v1/autonomy")
            ]);

            if (permsRes.status === 'fulfilled' && permsRes.value.ok) setPermissions(await permsRes.value.json());
            if (identRes.status === 'fulfilled' && identRes.value.ok) setIdentityMap(await identRes.value.json());
            if (agentsRes.status === 'fulfilled' && agentsRes.value.ok) setAllAgents(await agentsRes.value.json());
            if (autoRes.status === 'fulfilled' && autoRes.value.ok) {
                const loaded: AutonomyConfig = await autoRes.value.json();
                knownRelaxations.current = loaded.relaxations;
                setAutonomyConfig(loaded);
            }
        } catch (e) {
            logSSOTError(e, "useSecuritySettings:fetchSecurityData");
        }
    }, []);

    const savePermissions = async (newPerms: PermissionConfig) => {
        setIsSavingPermissions(true);
        const proxyUrl = getActiveProxyUrl();
        try {
            const res = await fetchTouka(proxyUrl, "/v1/permissions", {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(newPerms)
            });
            if (res.ok) {
                setPermissions(newPerms);
                toast.success(t('hooks.use_security_settings.permissions_saved_success'));
                return true;
            } else {
                toast.error(errorMsg("CONFIG_SAVE_FAILED"));
                return false;
            }
        } catch (err) {
            logSSOTError(err, "useSecuritySettings:savePermissions");
            toast.error(errorMsg("SYSTEM_ERROR"));
            return false;
        } finally {
            setIsSavingPermissions(false);
        }
    };

    const saveIdentity = async (newMap: IdentityMap) => {
        setIsSavingIdentity(true);
        const proxyUrl = getActiveProxyUrl();
        try {
            const res = await fetchTouka(proxyUrl, "/v1/identity", {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(newMap)
            });
            if (res.ok) {
                setIdentityMap(newMap);
                toast.success(t('hooks.use_security_settings.identity_saved_success'));
                return true;
            } else {
                toast.error(errorMsg("CONFIG_SAVE_FAILED"));
                return false;
            }
        } catch (err) {
            logSSOTError(err, "useSecuritySettings:saveIdentity");
            toast.error(errorMsg("SYSTEM_ERROR"));
            return false;
        } finally {
            setIsSavingIdentity(false);
        }
    };

    const saveAutonomy = async (newAuto: AutonomyConfig) => {
        setIsSavingAutonomy(true);
        const proxyUrl = getActiveProxyUrl();
        const known = knownRelaxations.current;
        const relaxations = newAuto.relaxations && Object.fromEntries(
            Object.entries(newAuto.relaxations).filter(([key, on]) => !on || known?.[key as keyof typeof known] !== on),
        );
        // 送出去的先當作不知道：後端存好了、回應卻沒收到時，下一次照畫面再送
        knownRelaxations.current = { ...known, ...Object.fromEntries(Object.keys(relaxations ?? {}).map((key) => [key, undefined])) };
        try {
            const res = await fetchTouka(proxyUrl, "/v1/autonomy", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                // 離開許可（ADR-0374）由它自己那一塊存：這裡不送，後端沿用現值，舊分頁才不會把關掉的開關又打開
                body: JSON.stringify({ ...newAuto, relaxations, away_permit: undefined })
            });
            if (res.ok) {
                knownRelaxations.current = newAuto.relaxations ?? known;
                setAutonomyConfig(prev => ({ ...newAuto, relaxations: newAuto.relaxations ?? prev?.relaxations }));
                toast.success(t('hooks.use_security_settings.autonomy_updated_success'));
                return true;
            } else {
                toast.error(errorMsg("CONFIG_SAVE_FAILED"));
                return false;
            }
        } catch (err) {
            logSSOTError(err, "useSecuritySettings:saveAutonomy");
            toast.error(errorMsg("SYSTEM_ERROR"));
            return false;
        } finally {
            setIsSavingAutonomy(false);
        }
    };

    return {
        permissions, setPermissions,
        identityMap, setIdentityMap,
        allAgents, setAllAgents,
        autonomyConfig, setAutonomyConfig,
        isSavingPermissions, isSavingIdentity, isSavingAutonomy,
        fetchSecurityData, savePermissions, saveIdentity, saveAutonomy
    };
}
