import { useTranslation } from "react-i18next";
import { AlertTriangle } from "lucide-react";
import { Button } from "@/components/ui/button";

interface Props {
  problem: string;
  onReload: () => void;
}

/** 設定讀不出來：說明原因，修好之後在這裡重讀；讀到之前不能存檔（ADR-0361）。 */
export function ConfigProblemNotice({ problem, onReload }: Props) {
  const { t } = useTranslation();
  return (
    <div
      role="alert"
      className="border-destructive/30 bg-destructive/5 flex items-start gap-3 rounded-2xl border p-4 text-sm"
    >
      <AlertTriangle className="text-destructive mt-0.5 h-5 w-5 shrink-0" />
      <div className="space-y-2">
        <p>{problem}</p>
        <p className="text-muted-foreground">{t("settings.config_problem.save_blocked")}</p>
        <Button variant="outline" size="sm" onClick={onReload}>
          {t("settings.config_problem.reload")}
        </Button>
      </div>
    </div>
  );
}
