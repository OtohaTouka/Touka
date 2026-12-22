"use client";

import { useState } from "react";
import { useTranslation } from "react-i18next";
import type { AutonomyConfig } from "@/lib/types";
import { Card, CardContent } from "@/components/ui/card";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { Input } from "@/components/ui/input";

type TurnCap = NonNullable<AutonomyConfig["turn_cap"]>;

/** 和後端 TurnCapConfig 的預設、上界一樣；後端會再驗一次。 */
const DEFAULT_CAP: TurnCap = { enabled: true, max_cost_usd: 5 };
const MAX_CAP_USD = 1000;

interface TurnCapCardProps {
  cap?: TurnCap;
  onChange: (cap: TurnCap) => void;
}

/** 一輪的花費上限（ADR-0372）：只有人類管理員能改，由後端擋（403 走存檔失敗的提示）。 */
export function TurnCapCard({ cap = DEFAULT_CAP, onChange }: TurnCapCardProps) {
  const { t } = useTranslation();
  // 打到一半的字（空的、0）不是合法金額：留在畫面上、不寫進設定，離開輸入框就回到設定裡的值
  const [draft, setDraft] = useState<string | null>(null);
  const changeAmount = (raw: string) => {
    setDraft(raw);
    const amount = Number(raw);
    if (amount > 0 && amount <= MAX_CAP_USD) onChange({ ...cap, max_cost_usd: amount });
  };
  return (
    <Card className="bg-muted/20 rounded-3xl border border-border">
      <CardContent className="pt-6 space-y-4">
        <div className="flex items-center justify-between gap-4">
          <div className="space-y-1">
            <Label className="text-xs font-bold text-foreground">{t('settings.autonomy_budget.turn_cap_label')}</Label>
            <p className="text-xs text-muted-foreground">{t('settings.autonomy_budget.turn_cap_desc')}</p>
          </div>
          <Switch
            aria-label={t('settings.autonomy_budget.turn_cap_enable_label')}
            checked={cap.enabled}
            onCheckedChange={enabled => onChange({ ...cap, enabled })}
          />
        </div>
        {cap.enabled && (
          <div className="flex items-center justify-between gap-4">
            <Label htmlFor="turn-cap-usd" className="text-xs font-bold text-foreground">
              {t('settings.autonomy_budget.turn_cap_limit_label')}
            </Label>
            <Input
              id="turn-cap-usd"
              type="number"
              min={0}
              max={MAX_CAP_USD}
              step="any"
              value={draft ?? cap.max_cost_usd}
              onChange={e => changeAmount(e.target.value)}
              onBlur={() => setDraft(null)}
              className="w-32 rounded-xl"
            />
          </div>
        )}
      </CardContent>
    </Card>
  );
}
