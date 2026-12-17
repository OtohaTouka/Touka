// src/components/chat/ToolStepTracker.tsx
"use client";

import type { ToolStep } from '@/lib/tree_history';
import type { TurnNotice } from '@/lib/chat/turnNotices';
import { isSubagentStep, SubagentCard } from './SubagentCard';
import { ToolStepRow } from './ToolStepRow';

interface ToolStepTrackerProps {
  steps: ToolStep[];
  /** chat-readability A2：工具編號 → 這一列的灰字（被擋下的原因等），顯示在那一列下面。 */
  notes?: ReadonlyMap<string, readonly TurnNotice[]>;
}

export function ToolStepTracker({ steps, notes }: ToolStepTrackerProps) {
  if (!steps || steps.length === 0) return null;

  return (
    <div className="flex flex-col gap-1.5 my-3 w-full max-w-full overflow-hidden border-l-2 border-primary/20 pl-3">
      {steps.map((step, idx) => (
        <ToolStepRow
          key={step.id || idx}
          step={step}
          notes={notes?.get(step.id)}
          card={isSubagentStep(step) && <SubagentCard step={step} />}
        />
      ))}
    </div>
  );
}
