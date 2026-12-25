import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { RefreshCw } from "lucide-react";
import { cn } from "@/lib/utils";
import { useConnectionSettings } from "@/hooks/settings/useConnectionSettings";
import { useConfirmToast } from "@/hooks/useConfirmToast";
import { useActiveProxyUrl } from "@/hooks/useActiveProxyUrl";
import { activeConnectionOf, activeProxyUrlOf } from "@/lib/connections";
import { editInList } from "@/lib/connectionEdit";
import { Connection } from "@/lib/types";
import { Button } from "@/components/ui/button";
import { ConfigProblemNotice } from "@/components/settings/ConfigProblemNotice";
import { ConnectionItem } from "./connections/ConnectionItem";
import { AddConnectionForm } from "./connections/AddConnectionForm";

interface Props {
    isSystemRefreshing: boolean;
    onRefresh: () => void;
}

export function ConnectionsTab({ isSystemRefreshing, onRefresh }: Props) {
    const { t } = useTranslation();
    const {
        connections,
        connectionStatus,
        loadProblem,
        fetchConnections,
        fetchConnectionStatus,
        testConnection,
        saveConnections,
        addConnection,
        removeConnection,
        updateConnection
    } = useConnectionSettings();
    const { confirmToast } = useConfirmToast();
    const proxyUrl = useActiveProxyUrl();
    const [editing, setEditing] = useState<Connection | null>(null);

    // 使用中連線：與 getActiveConnection() 相同判定，改自 React state 推導以即時反映勾選。
    const activeId = activeConnectionOf(connections)?.id ?? null;

    useEffect(() => {
        fetchConnections();
        fetchConnectionStatus();
    }, [fetchConnections, fetchConnectionStatus]);

    const handleToggle = (id: string, enabled: boolean) => {
        const updated = connections.map(c => c.id === id ? { ...c, enabled } : c);
        saveConnections(updated);
    };

    const handleRemove = (id: string) => {
        const conn = connections.find(c => c.id === id);
        confirmToast(
            t('settings.connections_tab.delete_confirm', { name: conn?.name ?? id }),
            () => {
                if (editing?.id === id) setEditing(null);
                removeConnection(id);
            },
            t('settings.connections_tab.delete_confirm_label'),
        );
    };

    return (
        <div className="space-y-8 animate-in fade-in slide-in-from-bottom-2 duration-300">
            <div className="flex items-center justify-between">
                <h4 className="text-sm font-bold text-foreground">{t('settings.connections_tab.heading')}</h4>
                <Button
                    variant="outline"
                    onClick={() => { onRefresh(); void fetchConnections(); }}
                    disabled={isSystemRefreshing}
                    className="flex items-center gap-2 text-sm px-6 h-11 rounded-full font-bold transition-all shadow-sm active:scale-95 border-primary/20 bg-primary/5 text-primary hover:bg-primary/10"
                >
                    <RefreshCw className={cn("w-4 h-4", isSystemRefreshing && "animate-spin")} />
                    {isSystemRefreshing ? t('settings.connections_tab.refreshing') : t('settings.connections_tab.refresh_system_info')}
                </Button>
            </div>

            {loadProblem && <ConfigProblemNotice problem={loadProblem} onReload={fetchConnections} />}

            <div className="space-y-4">
                {connections.map(conn => (
                    <ConnectionItem
                        key={conn.id}
                        conn={conn}
                        connectionStatus={connectionStatus}
                        isActive={conn.id === activeId}
                        onToggle={handleToggle}
                        onRemove={handleRemove}
                        onEdit={setEditing}
                        onTest={testConnection}
                    />
                ))}
                {connections.length === 0 && !loadProblem && (
                    <div className="rounded-3xl border-2 border-dashed border-border p-12 text-center text-sm italic text-muted-foreground">
                        {t('settings.connections_tab.empty_state')}
                    </div>
                )}
            </div>

            <AddConnectionForm
                key={editing ? editing.id : 'add'}
                onAdd={addConnection}
                editing={editing}
                switchesBackend={draft => !!editing
                    && activeProxyUrlOf(editInList(connections, editing.id, draft, false)) !== proxyUrl}
                onSave={async (id, draft, changeKey) => {
                    // 沒存成就留著表單，剛打的金鑰不用重打；等的時候改去編輯別條的話，不關別條的。
                    if (await updateConnection(id, draft, changeKey)) {
                        setEditing(cur => cur?.id === id ? null : cur);
                    }
                }}
                onCancelEdit={() => setEditing(null)}
            />
        </div>
    );
}