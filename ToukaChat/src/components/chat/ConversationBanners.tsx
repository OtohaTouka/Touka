"use client";

import { Trans } from 'react-i18next';
import { Activity, Folder } from 'lucide-react';

interface ConversationBannersProps {
  project?: { name: string };
  /** 模型離線時給它的名字。 */
  offlineModel?: string;
}

/** 對話最上面的兩條橫幅：連著哪個專案、模型離線只能看。 */
export function ConversationBanners({ project, offlineModel }: ConversationBannersProps) {
  return (
    <>
      {project && (
        <div className="flex items-center gap-2 p-3 bg-primary/5 border border-primary/20 rounded-xl text-primary font-medium text-sm">
          <Folder size={18} />
          <span>
            <Trans
              i18nKey="chat.chat_area.conversation_linked_project"
              values={{ name: project.name }}
              components={{ 1: <span className="font-bold underline" /> }}
            />
          </span>
          <div className="ml-auto text-xs opacity-70 px-2 py-0.5 bg-primary/10 rounded-full border border-primary/10 uppercase tracking-widest">
            Project Context Active
          </div>
        </div>
      )}

      {offlineModel && (
        <div className="flex items-center gap-2 p-3 bg-status-warning/10 border border-status-warning/20 rounded-xl text-status-warning font-medium text-sm">
          <Activity size={18} className="animate-pulse" />
          <span>
            <Trans
              i18nKey="chat.chat_area.model_offline_history_only"
              values={{ model: offlineModel }}
              components={{ 1: <span className="font-bold" /> }}
            />
          </span>
        </div>
      )}
    </>
  );
}
