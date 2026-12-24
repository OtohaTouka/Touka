import { useTranslation } from "react-i18next";
import { Button } from "@/components/ui/button";
import type { LocalFolderRemembered } from "@/lib/types";
import { NAMES_SEPARATOR } from "./LocalFolderSouls";

const PREFIX = "settings.local_helper_tab.souls.";

interface LocalRememberedFoldersProps {
    remembered: LocalFolderRemembered[];
    pending: boolean;
    onForget: (folder: LocalFolderRemembered) => void;
}

/** 開放名單上沒有、但還記得給誰的資料夾（ADR-0376）：小幫手沒連上時也看得到、清得掉。 */
export function LocalRememberedFolders({ remembered, pending, onForget }: LocalRememberedFoldersProps) {
    const { t } = useTranslation();
    if (!remembered.length) return null;

    return (
        <div className="space-y-2">
            <p className="text-xs text-muted-foreground">{t(`${PREFIX}remembered`)}</p>
            <ul className="space-y-2">
                {remembered.map((folder) => (
                    <li key={folder.id} className="flex items-center gap-2 text-xs text-foreground">
                        <span className="break-all">
                            {t(`${PREFIX}remembered_row`, { name: folder.name, names: folder.souls.join(t(NAMES_SEPARATOR)) })}
                        </span>
                        <Button
                            variant="outline"
                            size="sm"
                            disabled={pending}
                            aria-label={t(`${PREFIX}forget_label`, { name: folder.name })}
                            onClick={() => onForget(folder)}
                        >
                            {t(`${PREFIX}forget`)}
                        </Button>
                    </li>
                ))}
            </ul>
        </div>
    );
}
