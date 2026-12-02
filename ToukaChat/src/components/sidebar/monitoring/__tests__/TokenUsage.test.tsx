import { describe, it, expect } from 'vitest';
import { render, screen } from '@testing-library/react';
import { TokenUsage } from '../TokenUsage';
import type { SubagentOriginMap, TokenUsageMap } from '@/hooks/useSystemMonitoring';

describe('TokenUsage — P3b nested shape', () => {
  it('aggregates nested agent→provider stats into total tokens + cost', () => {
    const usage: TokenUsageMap = {
      Alice: {
        Anthropic: { prompt_tokens: 1000, completion_tokens: 200, total_cost_usd: 0.006 },
        Gemini: { prompt_tokens: 300, completion_tokens: 100, total_cost_usd: 0.0024 },
      },
    };
    render(<TokenUsage tokenUsage={usage} />);
    // total = 1000+200+300+100 = 1,600；cost = 0.006+0.0024 = 0.0084
    expect(screen.getByText('Alice')).toBeInTheDocument();
    expect(screen.getByText(/1,600/)).toBeInTheDocument();
    expect(screen.getByText(/\$0\.0084/)).toBeInTheDocument();
  });

  it('子代理寫出是誰派的、做什麼；無痕只寫誰派的；沒有資料是舊紀錄（chat-readability A2 PR B）', () => {
    const one = { OpenAI: { prompt_tokens: 1, completion_tokens: 1, total_cost_usd: 0 } };
    const usage: TokenUsageMap = {
      __subagent_aaaa0001__: one,
      __subagent_aaaa0002__: one,
      __subagent_aaaa0003__: one,
      __subagent_aaaa0004__: one,
    };
    const subagents: SubagentOriginMap = {
      __subagent_aaaa0001__: { parent_agent_id: 'Alice', label: 'docs', goal: '整理 docs 資料夾', started_at: 1, incognito: false },
      __subagent_aaaa0002__: { parent_agent_id: 'Alice', label: null, goal: null, started_at: 2, incognito: true },
      __subagent_aaaa0004__: { parent_agent_id: 'Bob', label: 'look-1', goal: null, started_at: 3, incognito: false },
    };
    render(<TokenUsage tokenUsage={usage} subagents={subagents} />);
    expect(screen.getByText('子代理・派它的：Alice・整理 docs 資料夾')).toBeInTheDocument();
    expect(screen.getByText('子代理・派它的：Alice・無痕')).toBeInTheDocument();
    expect(screen.getByText('子代理（舊紀錄）')).toBeInTheDocument();
    expect(screen.getByText('子代理・派它的：Bob・look-1')).toBeInTheDocument();
    expect(screen.getByTitle('__subagent_aaaa0003__')).toBeInTheDocument();
  });

  it('靈魂名字剛好是物件內建屬性（constructor）時照舊顯示名字', () => {
    const one = { OpenAI: { prompt_tokens: 1, completion_tokens: 1, total_cost_usd: 0 } };
    render(<TokenUsage tokenUsage={{ constructor: one, toString: one }} subagents={{}} />);
    expect(screen.getByText('constructor')).toBeInTheDocument();
    expect(screen.getByText('toString')).toBeInTheDocument();
  });

  it('shows a placeholder when there is no usage', () => {
    render(<TokenUsage tokenUsage={{}} />);
    expect(screen.getByText('No usage recorded')).toBeInTheDocument();
  });
});
