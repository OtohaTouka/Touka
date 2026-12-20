"use client";

import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { useEffortLevels } from "@/hooks/useEffortLevels";
import { effortOf, rememberEffort } from "@/lib/effort";
import type { Session } from "@/lib/types";

const DEFAULT = "default";

/** 思考強度選單（ADR-0363 PR 7）：模型收得了才出現。無痕對話不留紀錄，所以不能選（選了要記在瀏覽器）。 */
export function EffortSelector({ session, model }: { session?: Pick<Session, "id" | "incognito">; model: string }) {
  if (!session || session.incognito || !model) return null;
  return <EffortMenu key={`${session.id}|${model}`} sessionId={session.id} model={model} />;
}

function EffortMenu({ sessionId, model }: { sessionId: string; model: string }) {
  const { t } = useTranslation();
  const levels = useEffortLevels(model);
  const [chosen, setChosen] = useState(() => effortOf(sessionId));

  if (!levels.length) return null;
  const choose = (value: string) => {
    const level = value === DEFAULT ? undefined : value;
    rememberEffort(sessionId, level);
    setChosen(level);
  };
  return (
    <Select value={chosen && levels.includes(chosen) ? chosen : DEFAULT} onValueChange={choose}>
      <SelectTrigger aria-label={t("chat.effort.label")} title={t("chat.effort.hint")} className="h-8 bg-transparent border-none text-xs font-bold focus:ring-0 focus:ring-offset-0 cursor-pointer text-muted-foreground hover:text-primary hover:bg-primary/5 transition-all shadow-none px-2 w-auto gap-2">
        <SelectValue />
      </SelectTrigger>
      <SelectContent className="bg-popover border-border">
        {[DEFAULT, ...levels].map(level => (
          <SelectItem key={level} value={level}>{t(`chat.effort.levels.${level}`, level)}</SelectItem>
        ))}
        <p className="max-w-64 px-2 py-1.5 text-xs text-muted-foreground">{t("chat.effort.hint")}</p>
      </SelectContent>
    </Select>
  );
}
