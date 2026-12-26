import { useEffect, useId, useRef, useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { Button } from "@/components/ui/button";
import type { LocalFolderView, LocalRevokeRequest } from "@/lib/types";
import { quoted } from "./local_folder_words";

const PREFIX = "settings.local_helper_tab.";

export interface FolderAsking {
    folder: LocalFolderView;
    change: LocalRevokeRequest["change"];
}

function questionOf({ folder, change }: FolderAsking): string {
    if (change === "read_only") return "folders_confirm_read_only";
    if (change === "no_network") return "folders_confirm_no_network";
    return folder.executable ? "folders_confirm_remove_program" : "folders_confirm_remove";
}

interface LocalFolderChangeProps {
    /** 正在問的；沒有就不問。 */
    ask: FolderAsking | null;
    /** 讀不到有哪些專案在用：不能當成沒有。 */
    projectsUnread: boolean;
    onConfirm: (ask: FolderAsking) => void;
    onCancel: () => void;
    /** 按的那一列不在了、結果搬到這裡：每一個結果把焦點帶過來一次。 */
    moved?: object | null;
    /** 正在請小幫手改，或上次的結果。 */
    children: ReactNode;
}

/**
 * 縮小一個資料夾（ADR-0330 2b）：先問，再說正在做和結果。畫在按的那一列裡：清單長、或在手機上，
 * 寫在別處的話，按了像沒有反應，人會以為已經關掉了。
 */
export function LocalFolderChange({ ask, projectsUnread, onConfirm, onCancel, moved, children }: LocalFolderChangeProps) {
    const said = useRef<HTMLDivElement>(null);
    const brought = useRef<object | null>(null);
    useEffect(() => {
        if (!moved || moved === brought.current) return;
        brought.current = moved;
        // 焦點跟著那一列不見了才帶；人已經在別的地方就不搶
        if (document.activeElement === document.body) said.current?.focus();
    }, [moved]);
    return (
        <>
            {ask && (
                <Question
                    key={ask.change} // 同一列改按另一個：重新問，焦點也過去
                    ask={ask}
                    projectsUnread={projectsUnread}
                    onConfirm={() => {
                        said.current?.focus(); // 「確定」按完就不見了
                        onConfirm(ask);
                    }}
                    onCancel={onCancel}
                />
            )}
            {/* 一直都在，裡面的字變了讀螢幕的軟體才會念 */}
            <div ref={said} role="status" tabIndex={-1} className="space-y-2 text-sm text-foreground">{children}</div>
        </>
    );
}

type QuestionProps = Pick<LocalFolderChangeProps, "projectsUnread" | "onCancel"> & {
    ask: FolderAsking;
    onConfirm: () => void;
};

function Question({ ask, projectsUnread, onConfirm, onCancel }: QuestionProps) {
    const { t } = useTranslation();
    const { folder, change } = ask;
    const [opener] = useState(() => document.activeElement); // 按了哪個按鈕，取消時焦點還給它
    const question = useRef<HTMLParagraphElement>(null);
    const warnings = useId();
    useEffect(() => question.current?.focus(), []);

    /** 拿掉資料夾時，用它的專案會怎樣（照最新的名單）。 */
    const projects = () => {
        if (change !== "remove") return null;
        const names = (folder.projects ?? []).map((one) => one.name);
        if (names.length) return t(`${PREFIX}folders_confirm_projects`, { projects: quoted(t, names) });
        return projectsUnread ? t(`${PREFIX}folders_confirm_projects_unread`) : null;
    };
    const warning = projects();

    return (
        <div className="space-y-2 text-sm text-foreground">
            <p ref={question} tabIndex={-1}>{t(`${PREFIX}${questionOf(ask)}`, { name: folder.name })}</p>
            <div id={warnings} className="space-y-2">
                {change === "remove" && folder.executable && folder.network === false && (
                    <p>{t(`${PREFIX}folders_confirm_reopens_online`)}</p>
                )}
                {warning && <p>{warning}</p>}
            </div>
            <div className="flex gap-2">
                <Button size="sm" aria-describedby={warnings} onClick={onConfirm}>{t(`${PREFIX}confirm`)}</Button>
                <Button
                    variant="outline"
                    size="sm"
                    onClick={() => {
                        if (opener instanceof HTMLElement) opener.focus();
                        onCancel();
                    }}
                >
                    {t(`${PREFIX}cancel`)}
                </Button>
            </div>
        </div>
    );
}
