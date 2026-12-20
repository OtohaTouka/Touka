"use client";
import { useEffect, useState } from "react";
import { getActiveProxyUrl, fetchTouka } from "@/lib/connections";
import { logSSOTError } from "@/lib/error_handler";

interface FileTreeNode { path: string; type: string; children?: FileTreeNode[] }

function filesIn(nodes: FileTreeNode[]): string[] {
  return nodes.flatMap(node => (node.type === "directory" ? filesIn(node.children ?? []) : [node.path]));
}

/** 專案裡的檔案路徑（和專案頁的檔案樹同一份，最多四層）；`open` 每次變成真就重讀，靈魂剛寫的檔才看得到。 */
export function useProjectFilePaths(projectId: string | undefined, open: boolean): string[] {
  const [loaded, setLoaded] = useState<{ projectId?: string; paths: string[] }>({ paths: [] });

  useEffect(() => {
    if (!projectId || !open) return;
    let stale = false;
    void (async () => {
      try {
        const res = await fetchTouka(getActiveProxyUrl(), `/v1/ui/projects/${encodeURIComponent(projectId)}/files`);
        if (!res.ok) return;
        const paths = filesIn((await res.json()).tree ?? []);
        if (!stale) setLoaded({ projectId, paths });
      } catch (err) {
        logSSOTError(err, "useProjectFilePaths");
      }
    })();
    return () => { stale = true; };
  }, [projectId, open]);

  return loaded.projectId === projectId ? loaded.paths : [];
}
