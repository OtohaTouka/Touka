import { useState } from "react";
import { useTranslation } from "react-i18next";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { useAuth } from "@/contexts/AuthContext";
import { useDevChannel, type DevChannelActionResult } from "@/hooks/settings/useDevChannel";
import { errorMsg, logSSOTError } from "@/lib/error_handler";
import { formatToTaipeiTime } from "@/lib/time_utils";

type PendingAction = "turn_on" | "rotate" | "revoke" | null;

const K = "settings.dev_channel_tab";

/**
 * 開發者通道的開關與開發者憑證（ADR-0335 PR 2）。打開、重新產生、作廢都先確認；
 * 關閉是降低風險的動作，直接送。憑證明文只在 useDevChannel 的記憶體。
 */
export function DevChannelSwitchCard() {
    const { t } = useTranslation();
    const { user } = useAuth();
    const { status, failed, token, busy, setSwitch, createCredential, revokeCredential, hideToken } = useDevChannel();
    const [pending, setPending] = useState<PendingAction>(null);

    const run = async (action: () => Promise<DevChannelActionResult>) => {
        setPending(null);
        const result = await action();
        if (!result.ok) toast.error(result.code ? errorMsg(result.code) : t(`${K}.action_failed`));
    };

    const copyToken = async () => {
        if (!token) return;
        try {
            await navigator.clipboard.writeText(token);
            toast.success(t(`${K}.copied`));
        } catch (err) {
            logSSOTError(err, "DevChannelSwitchCard:copy");
            toast.error(t(`${K}.action_failed`));
        }
    };

    if (failed || !status) {
        return failed ? <p className="text-sm text-destructive">{t(`${K}.load_failed`)}</p> : null;
    }

    const me = user?.id ?? null;
    const someoneElse = status.enabled_by !== null && status.enabled_by !== me;
    const mine = status.enabled && !someoneElse;
    const confirmations: Record<Exclude<PendingAction, null>, string[]> = {
        turn_on: [
            `${K}.turn_on_confirm`,
            ...(status.enabled && someoneElse ? [`${K}.takeover_tools`] : []),
            ...(status.has_credential && someoneElse ? [`${K}.takeover_revokes`] : []),
        ],
        rotate: [`${K}.rotate_confirm`],
        revoke: [`${K}.revoke_confirm`],
    };
    const actions: Record<Exclude<PendingAction, null>, () => Promise<DevChannelActionResult>> = {
        turn_on: () => setSwitch(true),
        rotate: createCredential,
        revoke: revokeCredential,
    };
    const who = status.enabled_by === me ? t(`${K}.you`) : (status.enabled_by ?? "");
    const at = status.enabled_at ? formatToTaipeiTime(status.enabled_at * 1000) : "";

    return (
        <div className="bg-muted/20 border border-border rounded-3xl p-6 space-y-4">
            <p className="text-sm text-foreground">
                {status.enabled ? t(`${K}.status_on`, { who, at }) : t(`${K}.status_off`)}
            </p>
            <p className="text-sm text-foreground">
                {t(status.has_credential ? `${K}.has_credential` : `${K}.no_credential`)}
            </p>
            <p className="text-xs text-muted-foreground">{t(`${K}.off_note`)}</p>

            {token && (
                <div className="space-y-2">
                    <p className="text-sm font-bold text-foreground">{t(`${K}.token_title`)}</p>
                    <code className="block break-all text-sm bg-background border border-input rounded-xl py-2.5 px-4">{token}</code>
                    <p className="text-xs text-muted-foreground">{t(`${K}.token_where`)}</p>
                    <p className="text-xs text-muted-foreground">{t(`${K}.token_clipboard`)}</p>
                    <p className="text-xs text-muted-foreground">{t(`${K}.token_gone`)}</p>
                    <div className="flex gap-2">
                        <Button variant="outline" size="sm" onClick={() => void copyToken()}>
                            {t(`${K}.copy`)}
                        </Button>
                        <Button variant="outline" size="sm" onClick={hideToken}>
                            {t(`${K}.hide_token`)}
                        </Button>
                    </div>
                </div>
            )}

            {pending ? (
                <div className="space-y-2">
                    {confirmations[pending].map((key) => (
                        <p key={key} className="text-sm text-foreground">{t(key)}</p>
                    ))}
                    <div className="flex gap-2">
                        <Button size="sm" disabled={busy} onClick={() => void run(actions[pending])}>
                            {t(`${K}.confirm`)}
                        </Button>
                        <Button variant="outline" size="sm" onClick={() => setPending(null)}>
                            {t(`${K}.cancel`)}
                        </Button>
                    </div>
                </div>
            ) : (
                <div className="flex flex-wrap gap-2">
                    {!status.enabled && (
                        <Button size="sm" disabled={busy} onClick={() => setPending("turn_on")}>
                            {t(`${K}.turn_on`)}
                        </Button>
                    )}
                    {status.enabled && someoneElse && (
                        <Button size="sm" disabled={busy} onClick={() => setPending("turn_on")}>
                            {t(`${K}.take_over`)}
                        </Button>
                    )}
                    {status.enabled && (
                        <Button variant="outline" size="sm" disabled={busy} onClick={() => void run(() => setSwitch(false))}>
                            {t(`${K}.turn_off`)}
                        </Button>
                    )}
                    {mine && !status.has_credential && (
                        <Button size="sm" disabled={busy} onClick={() => void run(createCredential)}>
                            {t(`${K}.create`)}
                        </Button>
                    )}
                    {mine && status.has_credential && (
                        <Button size="sm" disabled={busy} onClick={() => setPending("rotate")}>
                            {t(`${K}.rotate`)}
                        </Button>
                    )}
                    {status.has_credential && (
                        <Button variant="outline" size="sm" disabled={busy} onClick={() => setPending("revoke")}>
                            {t(`${K}.revoke`)}
                        </Button>
                    )}
                </div>
            )}
        </div>
    );
}
