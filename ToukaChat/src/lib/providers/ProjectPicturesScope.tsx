"use client";

import React, { useMemo, useState } from "react";
import { PictureDialog } from "@/components/ui/PictureDialog";
import { pictureName, projectPictureApi, ProjectPictures } from "@/lib/projectPictures";
import { useChat } from "./ChatProvider";
import { useProjects } from "./ProjectProvider";
import { useSessionList } from "./SessionListProvider";

/** 後端給沒有專案的家對話記的編號（`async_db.PLACEHOLDER_PROJECT_ID`）：當成沒有專案。 */
const NO_PROJECT = "default";

/**
 * 目前對話的專案圖片（ADR-0386）。放大畫面整頁只有這一個：訊息捲出畫面被卸載時不會跟著關。
 * 給出去的值只看專案編號與在不在電腦上：串流時對話清單每段字都換新，圖不能跟著重畫。
 */
export function ProjectPicturesScope({ children }: { children: React.ReactNode }) {
  const { sessions } = useSessionList();
  const { activeSessionId } = useChat();
  const { projects } = useProjects();
  const [open, setOpen] = useState<{ projectId: string; path: string } | null>(null);
  const projectId = sessions.find((session) => session.id === activeSessionId)?.project_id;
  const onComputer = projects.find((project) => project.id === projectId)?.on_computer === true;
  const value = useMemo(() => (projectId && projectId !== NO_PROJECT
    ? { projectId, onComputer, openPicture: (path: string) => setOpen({ projectId, path }) }
    : null), [projectId, onComputer]);
  return (
    <ProjectPictures.Provider value={value}>
      {children}
      {open && (
        <PictureDialog path={projectPictureApi(open.projectId, open.path)} name={pictureName(open.path)} onClose={() => setOpen(null)} />
      )}
    </ProjectPictures.Provider>
  );
}
