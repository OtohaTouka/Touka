import { describe, it, expect } from 'vitest';
import { render, screen } from '@testing-library/react';
import { AgentActivityStrip } from '../AgentActivityStrip';
import { ProgressMap } from '@/lib/tree_history';

describe('AgentActivityStrip', () => {
  it('renders nothing when there is no progress', () => {
    const { container } = render(<AgentActivityStrip progress={undefined} />);
    expect(container).toBeEmptyDOMElement();
  });

  it('回覆失敗的原因不當成進度顯示（否則會多一個一直轉的膠囊）', () => {
    const only: ProgressMap = { generation_failure: { kind: 'generation_failure', error_type: 'rate_limit' } };
    const { container } = render(<AgentActivityStrip progress={only} />);
    expect(container).toBeEmptyDOMElement();
  });

  it('回覆失敗的原因旁邊的其他進度照常顯示', () => {
    const mixed: ProgressMap = {
      generation_failure: { kind: 'generation_failure', error_type: 'rate_limit' },
      react_slots: { kind: 'react_slots', current: 2, total: 5 },
    };
    render(<AgentActivityStrip progress={mixed} />);
    expect(screen.getByTestId('agent-activity-strip').children).toHaveLength(1);
  });

  it('renders a chip per active progress kind', () => {
    const progress: ProgressMap = {
      react_slots: { kind: 'react_slots', current: 2, total: 5 },
      repair: { kind: 'repair', attempt: 1, max: 3 },
    };
    render(<AgentActivityStrip progress={progress} />);
    expect(screen.getByText('工具輪 2/5')).toBeInTheDocument();
    expect(screen.getByText('自我修復 1/3')).toBeInTheDocument();
  });

  it('renders the group label with the agent alias', () => {
    const progress: ProgressMap = {
      group: { kind: 'group', index: 2, total: 3, agent: 'Bob' },
    };
    render(<AgentActivityStrip progress={progress} />);
    expect(screen.getByText('群聊 2/3 @Bob')).toBeInTheDocument();
  });

  it('renders the per-turn token_usage chip with cost', () => {
    const progress: ProgressMap = {
      token_usage: { kind: 'token_usage', total: 1200, cost: 0.0036 },
    };
    render(<AgentActivityStrip progress={progress} />);
    expect(screen.getByText('本回合 1,200 tok · $0.0036')).toBeInTheDocument();
  });

  it('審查員的花費另外一顆，排在本回合花費後面，本回合的數字不變（chat-readability A2 PR C）', () => {
    // 審查發生在回合中間，所以 review_usage 會比 token_usage 先到
    const progress: ProgressMap = {
      react_slots: { kind: 'react_slots', current: 2, total: 5 },
      review_usage: { kind: 'review_usage', total: 340, cost: 0.0012 },
      token_usage: { kind: 'token_usage', total: 1200, cost: 0.0036 },
    };
    render(<AgentActivityStrip progress={progress} />);
    const chips = Array.from(screen.getByTestId('agent-activity-strip').children).map(chip => chip.textContent);
    expect(chips).toEqual(['工具輪 2/5', '本回合 1,200 tok · $0.0036', '審查員 $0.0012']);
  });

  it('整輪合計排在最後，有上限就一起寫；關掉上限只寫金額；不到一分錢不寫成 0（ADR-0372）', () => {
    const chips = (progress: ProgressMap) => {
      const { container, unmount } = render(<AgentActivityStrip progress={progress} />);
      const texts = Array.from(container.querySelectorAll('span')).map(chip => chip.textContent);
      unmount();
      return texts;
    };
    expect(chips({
      turn_spend: { kind: 'turn_spend', cost: 0.42, cap: 5, estimated: false },
      review_usage: { kind: 'review_usage', cost: 0.0012 },
      token_usage: { kind: 'token_usage', total: 1200, cost: 0.0036 },
    })).toEqual(['本回合 1,200 tok · $0.0036', '審查員 $0.0012', '本輪合計 $0.42／$5.00']);
    expect(chips({ turn_spend: { kind: 'turn_spend', cost: 1.5, cap: null } })).toEqual(['本輪合計 $1.50']);
    expect(chips({ turn_spend: { kind: 'turn_spend', cost: 0.0000184, cap: 0.00001 } })).toEqual(['本輪合計 $0.000018／$0.00001']);
  });

  it.each([
    ['running', '正在整理較早的對話…'],
    ['done', '已整理較早的對話'],
    ['failed', '沒能整理較早的對話，這一輪照常繼續'],
  ])('一輪內整理較早的對話：%s（ADR-0369）', (state, text) => {
    render(<AgentActivityStrip progress={{ compaction: { kind: 'compaction', state } }} />);
    expect(screen.getByText(text)).toBeInTheDocument();
  });

  it.each([['running', 0], ['done', 1]])('這一輪已經停了：整理狀態是 %s 時畫幾顆', (state, count) => {
    render(<AgentActivityStrip ended progress={{ compaction: { kind: 'compaction', state } }} />);
    expect(screen.queryAllByText(/整理.*較早的對話/)).toHaveLength(count);
  });

  it('只有審查員的花費（本回合的還沒到）也照樣顯示', () => {
    render(<AgentActivityStrip progress={{ review_usage: { kind: 'review_usage', total: 10, cost: 0.0001 } }} />);
    expect(screen.getByText('審查員 $0.0001')).toBeInTheDocument();
  });
});
