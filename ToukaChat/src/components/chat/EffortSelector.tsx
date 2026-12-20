"use client";

import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { fetchTouka, getActiveProxyUrl } from "@/lib/connections";
import { effortOf, rememberEffort } from "@/lib/effort";
import { logSSOTError } from "@/lib/error_handler";

const DEFAULT = "default";

/** 思考強度選單（ADR-0363 PR 7）：模型收得了才出現。換對話或換模型時用新的 `key` 重新掛上。 */
export function EffortSelector({ sessionId, model }: { sessionId: string; model: string }) {
  const { t } = useTranslation();
  const [levels, setLevels] = useState<string[]>([]);
  const [chosen, setChosen] = useState(() => effortOf(sessionId));

  useEffect(() => {
    let stale = false;
    void (async () => {
      try {
        const res = await fetchTouka(getActiveProxyUrl(), `/v1/ui/effort-levels?model=${encodeURIComponent(model)}`);
        const found: { levels?: string[] } = res.ok ? await res.json() : {};
        if (!stale) setLevels(found.levels ?? []);
      } catch (err) {
        logSSOTError(err, "EffortSelector");
      }
    })();
    return () => { stale = true; };
  }, [model]);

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
        <p className="px-2 py-1.5 text-xs text-muted-foreground">{t("chat.effort.hint")}</p>
      </SelectContent>
    </Select>
  );
}
