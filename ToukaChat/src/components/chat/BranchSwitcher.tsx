"use client";

import { useTranslation } from "react-i18next";
import { ChevronLeft, ChevronRight } from "lucide-react";

interface BranchSwitcherProps {
  /** 同一個上一則底下的幾個版本（照順序）。 */
  siblings: string[];
  /** 現在這則在 `siblings` 裡的位置。 */
  index: number;
  onSwitch: (id: string) => void;
}

/** 同一則的幾個版本之間切換（‹ 1/2 ›）；一般的泡泡與「繼續」的提示那則（ADR-0367）共用。 */
export function BranchSwitcher({ siblings, index, onSwitch }: BranchSwitcherProps) {
  const { t } = useTranslation();
  return (
    <div className="flex items-center gap-1 bg-muted/50 rounded-full px-1.5 py-0.5 border border-border ml-1">
      <button
        disabled={index <= 0}
        onClick={() => onSwitch(siblings[index - 1])}
        className="p-1.5 text-xs disabled:opacity-20 hover:text-primary"
        title={t('chat.message_item.previous_branch')}
      >
        <ChevronLeft size={12} />
      </button>
      <span className="text-xs font-black text-muted-foreground tabular-nums">
        {index + 1}/{siblings.length}
      </span>
      <button
        disabled={index >= siblings.length - 1}
        onClick={() => onSwitch(siblings[index + 1])}
        className="p-1.5 text-xs disabled:opacity-20 hover:text-primary"
        title={t('chat.message_item.next_branch')}
      >
        <ChevronRight size={12} />
      </button>
    </div>
  );
}
