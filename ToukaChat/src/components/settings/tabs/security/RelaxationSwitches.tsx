import { useTranslation } from "react-i18next";
import { RefreshCw, Timer } from "lucide-react";
import type { AutonomyConfig } from "@/lib/types";
import { useRelaxationSettings, type RelaxationKey } from "@/hooks/settings/useRelaxationSettings";
import { Card, CardContent } from "@/components/ui/card";
import { Label } from "@/components/ui/label";
import { Button } from "@/components/ui/button";
import { Switch } from "@/components/ui/switch";

/** 放寬類的開關清單（OCP：之後的放寬加一列，不改這個元件）。 */
const RELAXATION_SWITCHES: readonly { key: RelaxationKey; label: string; help: string }[] = [
  {
    key: "card_waits_for_owner",
    label: "settings.relaxations.card_waits_for_owner",
    help: "settings.relaxations.card_waits_for_owner_help",
  },
  {
    key: "readonly_commands",
    label: "settings.relaxations.readonly_commands",
    help: "settings.relaxations.readonly_commands_help",
  },
  {
    key: "dynamic_shell_review",
    label: "settings.relaxations.dynamic_shell_review",
    help: "settings.relaxations.dynamic_shell_review_help",
  },
  {
    key: "yolo_chains",
    label: "settings.relaxations.yolo_chains",
    help: "settings.relaxations.yolo_chains_help",
  },
  {
    key: "new_project_folder",
    label: "settings.relaxations.new_project_folder",
    help: "settings.relaxations.new_project_folder_help",
  },
];

interface Props {
  autonomyConfig: AutonomyConfig | null;
  setAutonomyConfig: (a: AutonomyConfig | null) => void;
  isSavingAutonomy: boolean;
  saveAutonomy: (a: AutonomyConfig) => Promise<boolean>;
}

/** 「少按卡」：放寬類的開關（ADR-0370）。只有人類管理員能存；說明寫關掉之後會怎樣。 */
export function RelaxationSwitches({ autonomyConfig, setAutonomyConfig, isSavingAutonomy, saveAutonomy }: Props) {
  const { t } = useTranslation();
  const { editable, isOn, setRelaxation } = useRelaxationSettings(autonomyConfig, setAutonomyConfig);
  if (!autonomyConfig) return null;

  return (
    <section className="space-y-6 pt-12 border-t border-border">
      <div className="flex items-center justify-between gap-4">
        <div className="space-y-1">
          <h4 className="text-sm font-bold flex items-center gap-2 text-foreground">
            <Timer className="w-5 h-5 text-primary" /> {t("settings.relaxations.title")}
          </h4>
          <p className="text-xs text-muted-foreground">{t("settings.relaxations.description")}</p>
        </div>
        <Button
          onClick={() => void saveAutonomy(autonomyConfig)}
          disabled={isSavingAutonomy || !editable}
          className="bg-primary-button text-white rounded-xl text-xs font-bold hover:opacity-90 transition-all shadow-lg shadow-primary/20"
        >
          {isSavingAutonomy ? <RefreshCw className="w-3 h-3 animate-spin" /> : t("settings.relaxations.save_button")}
        </Button>
      </div>
      <Card className="bg-muted/20 rounded-3xl border border-border">
        <CardContent className="pt-6 space-y-4">
          {RELAXATION_SWITCHES.map(({ key, label, help }) => (
            <div key={key} className="flex items-start justify-between gap-4">
              <div className="space-y-1">
                <Label htmlFor={`relaxation-${key}`} className="text-xs font-bold text-foreground">{t(label)}</Label>
                <p className="text-xs text-muted-foreground">{t(help)}</p>
              </div>
              <Switch
                id={`relaxation-${key}`}
                checked={isOn(key)}
                disabled={!editable}
                onCheckedChange={on => setRelaxation(key, on)}
              />
            </div>
          ))}
        </CardContent>
      </Card>
    </section>
  );
}
