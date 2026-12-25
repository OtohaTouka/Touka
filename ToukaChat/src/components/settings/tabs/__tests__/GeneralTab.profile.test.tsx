/** 個人資料只送改過的欄位：以前存進去的超長頭像網址，不會讓改名字也存不了（ADR-0381）。 */
import { expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';

const { updateOwnProfile, user } = vi.hoisted(() => ({
  updateOwnProfile: vi.fn().mockResolvedValue(true),
  user: { id: 'u1', email: 'a@example.com', role: 'normal', display_name: '舊名字',
    avatar_url: `data:image/png;base64,${'A'.repeat(5000)}`, bio: null },
}));
vi.mock('@/hooks/settings/useUserSettings', () => ({ useUserSettings: () => ({ updateOwnProfile, isSavingUser: false }) }));
vi.mock('@/contexts/AuthContext', () => ({ useAuth: () => ({ user, refreshUser: vi.fn() }) }));
vi.mock('@/lib/providers/SessionListProvider', () => ({ useSessionList: () => ({ sessions: [] }) }));
vi.mock('@/lib/providers/ModelProvider', () => ({ useModels: () => ({ selectedModel: '' }) }));
vi.mock('@/lib/providers/AgentProvider', () => ({ useAgents: () => ({ selectedAgentId: '' }) }));
vi.mock('@/components/settings/SettingsDirtyContext', () => ({ useDirtyGuard: vi.fn() }));
vi.mock('@/components/settings/tabs/ChangePassword', () => ({ ChangePassword: () => null }));
vi.mock('@/components/settings/tabs/mcp/McpOwnerDelegationPanel', () => ({ McpOwnerDelegationPanel: () => null }));

import { GeneralTab } from '../GeneralTab';

it('只改名字：頭像網址和自我介紹都不送', async () => {
  render(<GeneralTab />);
  fireEvent.change(screen.getByDisplayValue('舊名字'), { target: { value: '新名字' } });
  fireEvent.click(screen.getByRole('button', { name: '儲存個人資料' }));
  await waitFor(() => expect(updateOwnProfile).toHaveBeenCalledWith({ display_name: '新名字' }));
});
