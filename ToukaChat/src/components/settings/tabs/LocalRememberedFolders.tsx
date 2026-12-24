import { useTranslation } from "react-i18next";
import { Button } from "@/components/ui/button";
import { useLocalFolderSouls } from "@/hooks/settings/useLocalFolderSouls";
import type { LocalFolderRemembered } from "@/lib/types";
import { LocalSoulsNotice } from "./LocalFolderSouls";

const PREFIX = "settings.local_helper_tab.souls.";

interface LocalRememberedFoldersProps {
    remembered: LocalFolderRemembered[];
    onChanged: () => void;
}

/** 現在沒有開放、但還記得給誰的資料夾（ADR-0378）：同一個位置再開放就沿用，不要的可以清掉。 */
export function LocalRememberedFolders({ remembered, onChanged }: LocalRememberedFoldersProps) {
    const { t } = useTranslation();
    const { pending, outcome, change } = useLocalFolderSouls();
    if (!remembered.length) return <LocalSoulsNotice outcome={outcome} />;

    return (
        <div className="space-y-2">
            <p className="text-xs text-muted-foreground">{t(`${PREFIX}remembered`)}</p>
            <ul className="space-y-2">
                {remembered.map((folder) => (
                    <li key={folder.id} className="flex items-center gap-2 text-xs text-foreground">
                        <span className="break-all">
                            {t(`${PREFIX}remembered_row`, { name: folder.name, names: folder.souls.join("、") })}
                        </span>
                        <Button
                            variant="outline"
                            size="sm"
                            disabled={pending}
                            aria-label={t(`${PREFIX}forget_label`, { name: folder.name })}
                            onClick={() => void change(folder.id, folder.souls, false).then(onChanged)}
                        >
                            {t(`${PREFIX}forget`)}
                        </Button>
                    </li>
                ))}
            </ul>
            <LocalSoulsNotice outcome={outcome} />
        </div>
    );
}
