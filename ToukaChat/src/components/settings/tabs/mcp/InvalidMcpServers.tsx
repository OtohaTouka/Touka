import { useTranslation } from "react-i18next";
import { Trash2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { useConfirmToast } from "@/hooks/useConfirmToast";
import { InvalidMcpServer } from "@/lib/types";

interface Props {
  servers: InvalidMcpServer[];
  onRemove: (name: string) => void;
}

/** 設定檔裡這一頁看不懂的幾台：說出哪裡不對；存別台時照原樣留著，按刪除才刪（ADR-0361）。 */
export function InvalidMcpServers({ servers, onRemove }: Props) {
  const { t } = useTranslation();
  const { confirmToast } = useConfirmToast();
  if (servers.length === 0) return null;
  return (
    <section aria-label={t("settings.my_servers_view.invalid_heading")} className="space-y-2 text-sm">
      <h4 className="text-foreground font-bold">{t("settings.my_servers_view.invalid_heading")}</h4>
      <p className="text-muted-foreground text-xs">{t("settings.my_servers_view.invalid_hint")}</p>
      <ul className="space-y-2">
        {servers.map(({ name, where, kind }) => (
          <li
            key={name}
            className="border-destructive/30 bg-destructive/5 flex items-center justify-between gap-3 rounded-2xl border px-4 py-3"
          >
            <div className="min-w-0">
              <p className="truncate font-bold">{name}</p>
              <p className="text-muted-foreground text-xs break-words">
                {where
                  ? t("settings.my_servers_view.invalid_where", { where, kind })
                  : t("settings.my_servers_view.invalid_whole", { kind })}
              </p>
            </div>
            <Button
              variant="ghost"
              size="sm"
              aria-label={t("settings.my_servers_view.invalid_remove", { name })}
              onClick={() =>
                confirmToast(
                  t("settings.my_servers_view.confirm_remove_message", { key: name }),
                  () => onRemove(name),
                  t("settings.my_servers_view.confirm_remove_action"),
                )
              }
            >
              <Trash2 className="h-4 w-4" />
            </Button>
          </li>
        ))}
      </ul>
    </section>
  );
}
