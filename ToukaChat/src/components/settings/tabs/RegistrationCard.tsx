"use client";

import { useTranslation } from "react-i18next";
import { Card, CardContent } from "@/components/ui/card";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { useRegistrationSetting } from "@/hooks/settings/useRegistrationSetting";

/** 開放自己註冊（ADR-0381）：按了就生效；只有人類管理員能改，由後端擋。 */
export function RegistrationCard() {
  const { t } = useTranslation();
  const { open, isSaving, save } = useRegistrationSetting();
  if (open === undefined) return null;
  return (
    <Card className="bg-muted/20 rounded-3xl border border-border">
      <CardContent className="flex items-center justify-between gap-4">
        <div className="space-y-1">
          <Label className="text-xs font-bold text-foreground">{t('settings.users_tab.registration_label')}</Label>
          <p className="text-xs text-muted-foreground">{t('settings.users_tab.registration_desc')}</p>
          <p className="text-xs text-muted-foreground">{t('settings.users_tab.registration_tunnel_note')}</p>
        </div>
        <Switch
          aria-label={t('settings.users_tab.registration_label')}
          checked={open}
          aria-disabled={isSaving}
          className="aria-disabled:opacity-50"
          onCheckedChange={next => void save(next)}
        />
      </CardContent>
    </Card>
  );
}
