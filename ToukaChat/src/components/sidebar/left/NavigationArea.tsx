"use client";

import React from 'react';
import {
  Folder, UserCircle, Wrench, Activity, Database, Settings, LogOut, MonitorX, Menu
} from "lucide-react";
import { toast } from 'sonner';
import { cn } from '@/lib/utils';
import { useAuth } from '@/contexts/AuthContext';
import { useTranslation } from "react-i18next";
import type { LogoutEverywhereOutcome } from '@/lib/connections';
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";

/** 按下登出後，確認狀態留多久。 */
const LOGOUT_CONFIRM_MS = 3000;

/** 兩種登出（ADR-0336）：只登出這裡，或登出所有地方。各自要按兩下。 */
type LogoutKind = 'here' | 'everywhere';

const MENU_ITEM_CLASS = "flex items-center gap-2 px-2 py-2 text-sm font-bold rounded-lg cursor-pointer transition-colors";

interface NavigationAreaProps {
  activeMode: string;
  isHybrid: boolean;
  onProjectsClick: () => void;
  onSoulClick: () => void;
  onStudioClick: () => void;
  onPulseClick: () => void;
  onVaultClick: () => void;
  onSettingsClick: () => void;
}

export function NavigationArea({
  activeMode,
  isHybrid,
  onProjectsClick,
  onSoulClick,
  onStudioClick,
  onPulseClick,
  onVaultClick,
  onSettingsClick
}: NavigationAreaProps) {
  const { t } = useTranslation();
  // 哪一種登出正在等第二下；同時只有一種
  const [pendingLogout, setPendingLogout] = React.useState<LogoutKind | null>(null);
  const logoutTimer = React.useRef<ReturnType<typeof setTimeout> | null>(null);
  // 登出所有地方送出中（最多 10 秒）：兩種登出都不動，項目顯示處理中；ref 擋重送，state 給畫面
  const sending = React.useRef(false);
  const [sendingEverywhere, setSendingEverywhere] = React.useState(false);
  const { logout, logoutEverywhere, user } = useAuth();

  const clearLogoutTimer = React.useCallback(() => {
    if (logoutTimer.current !== null) clearTimeout(logoutTimer.current);
    logoutTimer.current = null;
  }, []);

  React.useEffect(() => clearLogoutTimer, [clearLogoutTimer]);

  const notifyLogoutEverywhere = (outcome: LogoutEverywhereOutcome) => {
    // 成功或這處本來就失效時畫面換成登入頁，提示會跟著卸載，結果由登入頁顯示（logoutNotice）；
    // 留在原畫面的這兩種要讓使用者知道其他地方可能還登入著
    if (outcome === 'failed') toast.error(t('sidebar.navigation_area.logout_everywhere_failed'));
    else if (outcome === 'uncertain') toast.warning(t('sidebar.navigation_area.logout_everywhere_uncertain'));
  };

  const runLogoutEverywhere = async () => {
    if (sending.current) return;
    sending.current = true;
    setSendingEverywhere(true);
    try {
      notifyLogoutEverywhere(await logoutEverywhere());
    } finally {
      sending.current = false;
      setSendingEverywhere(false);
    }
  };

  const handleLogout = (kind: LogoutKind) => (event: Event) => {
    // 確認型選項（§4 UX Sovereignty）：第一下要留在選單裡顯示確認，不能讓選單自動關掉。
    event.preventDefault();
    if (sending.current) return;
    clearLogoutTimer();
    if (pendingLogout !== kind) {
      // 第一下，或從另一種登出換過來：重新等第二下
      setPendingLogout(kind);
      logoutTimer.current = setTimeout(() => setPendingLogout(null), LOGOUT_CONFIRM_MS);
      return;
    }
    setPendingLogout(null);
    if (kind === 'here') void logout();
    else void runLogoutEverywhere();
  };

  const handleOpenChange = (open: boolean) => {
    if (open) return;
    clearLogoutTimer();
    setPendingLogout(null);
  };

  const logoutItems: { kind: LogoutKind; icon: typeof LogOut; label: string; confirm: string }[] = [
    { kind: 'here', icon: LogOut, label: t('sidebar.navigation_area.logout'), confirm: t('sidebar.navigation_area.logout_confirm') },
    {
      kind: 'everywhere',
      icon: MonitorX,
      label: sendingEverywhere ? t('sidebar.navigation_area.logout_everywhere_sending') : t('sidebar.navigation_area.logout_everywhere'),
      confirm: t('sidebar.navigation_area.logout_everywhere_confirm'),
    },
  ];

  // Configuration matrix for navigation (SOLID: OCP)
  const navItems = [
    { id: 'projects', icon: <Folder className="w-4 h-4" />, label: t('sidebar.navigation_area.nav_projects'), onSelect: onProjectsClick, visible: true },
    { id: 'soul', icon: <UserCircle className="w-4 h-4" />, label: t('sidebar.navigation_area.nav_soul'), onSelect: onSoulClick, visible: isHybrid },
    { id: 'studio', icon: <Wrench className="w-4 h-4" />, label: t('sidebar.navigation_area.nav_studio'), onSelect: onStudioClick, visible: true },
    { id: 'pulse', icon: <Activity className="w-4 h-4" />, label: t('sidebar.navigation_area.nav_pulse'), onSelect: onPulseClick, visible: isHybrid },
    { id: 'vault', icon: <Database className="w-4 h-4" />, label: t('sidebar.navigation_area.nav_vault'), onSelect: onVaultClick, visible: isHybrid },
    { id: 'settings', icon: <Settings className="w-4 h-4" />, label: t('sidebar.navigation_area.nav_settings'), onSelect: onSettingsClick, visible: true },
  ].filter((item) => item.visible);

  const name = user?.display_name || user?.email || t('sidebar.navigation_area.menu');
  // 選單收起來時看不到哪一項是目前畫面，按鈕上要標出來
  const currentPage = navItems.find((item) => item.id === activeMode)?.label;

  return (
    <div className="flex flex-col gap-1 border-t border-border pt-3 mt-auto w-full">
      {/* modal={false}：選了項目會同時關掉手機抽屜，強制模式可能把整頁的點擊留在關閉狀態 */}
      <DropdownMenu modal={false} onOpenChange={handleOpenChange}>
        <DropdownMenuTrigger asChild>
          <button
            type="button"
            aria-label={currentPage
              ? t('sidebar.navigation_area.menu_aria_page', { name, page: currentPage })
              : t('sidebar.navigation_area.menu_aria', { name })}
            className="group flex items-center gap-3 px-3 py-2 rounded-xl transition-all w-full text-muted-foreground hover:text-foreground hover:bg-accent focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary"
          >
            <Menu className="w-5 h-5 shrink-0" />
            <span className="text-base font-bold truncate">{name}</span>
            {/* primary 小字在 accent 上對比不足 4.5:1，滑鼠移上時換色 */}
            {currentPage && <span className="ml-auto text-xs font-bold text-primary group-hover:text-foreground shrink-0">{currentPage}</span>}
          </button>
        </DropdownMenuTrigger>
        <DropdownMenuContent side="top" align="start" className="z-50 w-56 rounded-xl border border-border bg-popover p-1 shadow-xl">
          {navItems.map((item) => (
            <DropdownMenuItem
              key={item.id}
              onSelect={item.onSelect}
              aria-current={activeMode === item.id ? 'page' : undefined}
              // WCAG 1.4.3（A5 axe 實測）：primary 字 on primary/10 wash 為 4.44:1 差一線
              // → wash 降為 /5（4.9:1 ✓），品牌色文字不動
              className={cn(MENU_ITEM_CLASS, activeMode === item.id ? 'text-primary bg-primary/5' : 'text-muted-foreground hover:text-foreground hover:bg-accent')}
            >
              {item.icon}
              {item.label}
            </DropdownMenuItem>
          ))}
          {logoutItems.map(({ kind, icon: Icon, label, confirm }) => (
            <DropdownMenuItem
              key={kind}
              disabled={sendingEverywhere}
              onSelect={handleLogout(kind)}
              className={cn(MENU_ITEM_CLASS, 'text-muted-foreground hover:text-foreground hover:bg-accent')}
            >
              <Icon className={cn("w-4 h-4 transition-colors", pendingLogout === kind ? "text-status-error" : "text-muted-foreground")} />
              {pendingLogout === kind ? confirm : label}
            </DropdownMenuItem>
          ))}
        </DropdownMenuContent>
      </DropdownMenu>
    </div>
  );
}
