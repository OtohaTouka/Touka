import { useState } from "react";
import { useTranslation } from "react-i18next";
import { DoorOpen, RefreshCw } from "lucide-react";
import type { User } from "@/lib/types";
import { useAwayPermitSettings } from "@/hooks/settings/useAwayPermitSettings";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";

/** 和後端 AwayPermitAccount 的預設、上界一樣；後端會再驗一次。 */
const DEFAULT_USD = 20;
const MAX_USD = 1000;
/** 有勾選、但金額不能用：照打的留著、不能存，不然會悄悄存成打到一半的數字。 */
const outOfRange = (most?: number | null) => most != null && !(most > 0 && most <= MAX_USD);

interface AccountRowProps {
  user: User;
  /** 一張最多多少；null＝沒勾選。 */
  most: number | null;
  onChange: (most: number | null) => void;
}

function AccountRow({ user, most, onChange }: AccountRowProps) {
  const { t } = useTranslation();
  const [typing, setTyping] = useState<string | null>(null); // 照打的顯示：空的不會自己變成 0
  const name = user.display_name || user.email;
  const isAdmin = user.role === "admin";
  return (
    <li className="flex min-h-10 flex-wrap items-center gap-3">
      <Checkbox
        id={`away-permit-${user.id}`}
        checked={isAdmin || most !== null}
        disabled={isAdmin}
        onCheckedChange={(on) => onChange(on === true ? DEFAULT_USD : null)}
      />
      <Label htmlFor={`away-permit-${user.id}`} className="min-w-28 flex-1 break-words text-xs text-foreground">
        {name}
      </Label>
      {isAdmin && <span className="text-xs text-muted-foreground">{t("settings.away_permit.admin_note")}</span>}
      {!isAdmin && most !== null && (
        <Input
          type="number"
          min={0}
          max={MAX_USD}
          step="any"
          aria-label={t("settings.away_permit.limit_label", { name })}
          value={typing ?? most}
          onChange={({ target: { value } }) => {
            setTyping(value);
            onChange(Number(value));
          }}
          onBlur={() => setTyping(null)}
          className="w-32 rounded-xl"
        />
      )}
      {outOfRange(most) && (
        <p role="alert" className="w-full text-xs text-destructive">{t("settings.away_permit.bad_amount")}</p>
      )}
    </li>
  );
}

/** 「離開許可」：誰能在離開前准靈魂繼續跑指令、一張最多多少（ADR-0374）。只有人類管理員能存。 */
export function AwayPermitSettings({ othersSaving }: { othersSaving: boolean }) {
  const { t } = useTranslation();
  const { config, hasReviewer, users, loading, draft, setEnabled, setAccount, saving, save } = useAwayPermitSettings(othersSaving);
  const mostFor = (id: string) => {
    if (id in draft.accounts) return draft.accounts[id];
    return config?.accounts?.[id]?.max_total_usd ?? null;
  };

  return (
    <section className="space-y-6 pt-12 border-t border-border">
      <div className="flex items-center justify-between gap-4">
        <div className="space-y-1">
          <h4 className="text-sm font-bold flex items-center gap-2 text-foreground">
            <DoorOpen className="w-5 h-5 text-primary" /> {t("settings.away_permit.title")}
          </h4>
          <p className="text-xs text-muted-foreground">{t("settings.away_permit.description")}</p>
        </div>
        <Button
          onClick={() => void save()}
          disabled={saving || !config || Object.values(draft.accounts).some(outOfRange)}
          className="bg-primary-button text-white rounded-xl text-xs font-bold hover:opacity-90 transition-all shadow-lg shadow-primary/20"
        >
          {saving ? <RefreshCw className="w-3 h-3 animate-spin" /> : t("settings.away_permit.save_button")}
        </Button>
      </div>
      {!loading && !config && <p className="text-xs text-destructive">{t("settings.away_permit.load_failed")}</p>}
      {config && (
        <Card className="bg-muted/20 rounded-3xl border border-border">
          <CardContent className="pt-6 space-y-4">
            {!hasReviewer && <p className="text-xs text-destructive">{t("settings.away_permit.no_reviewer")}</p>}
            <div className="flex items-start justify-between gap-4">
              <div className="space-y-1">
                <Label htmlFor="away-permit-enabled" className="text-xs font-bold text-foreground">
                  {t("settings.away_permit.enabled")}
                </Label>
                <p className="text-xs text-muted-foreground">{t("settings.away_permit.enabled_help")}</p>
              </div>
              <Switch id="away-permit-enabled" checked={draft.enabled ?? config.enabled} onCheckedChange={setEnabled} />
            </div>
            {!loading && !users && <p className="text-xs text-destructive">{t("settings.away_permit.users_failed")}</p>}
            {users && (
              <div className="space-y-1">
                <p className="text-xs font-bold text-foreground">{t("settings.away_permit.accounts_title")}</p>
                <p className="text-xs text-muted-foreground">{t("settings.away_permit.accounts_help")}</p>
                <ul className="space-y-2 pt-2">
                  {users.map((user) => (
                    <AccountRow key={user.id} user={user} most={mostFor(user.id)} onChange={(most) => setAccount(user.id, most)} />
                  ))}
                </ul>
              </div>
            )}
          </CardContent>
        </Card>
      )}
    </section>
  );
}
