/** 個人資料只送改過的欄位：以前存進去的超長頭像網址，不會讓改名字也存不了（ADR-0381）。 */
import { beforeEach, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';

const { updateOwnProfile, user } = vi.hoisted(() => ({
  updateOwnProfile: vi.fn(),
  user: { id: 'u1', email: 'a@example.com', role: 'normal', display_name: 'Touka',
    avatar_url: `data:image/png;base64,${'A'.repeat(5000)}`, bio: '以前寫的介紹' },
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

beforeEach(() => { updateOwnProfile.mockReset().mockResolvedValue(true); });

it.each([
  ['只改名字：頭像網址和自我介紹都不送', 'display_name', '新名字'],
  ['只改大小寫也算改過', 'display_name', 'TOUKA'],
  ['清空頭像網址：送空的', 'avatar_url', ''],
  ['清空自我介紹：送空的', 'bio', ''],
  ['超過上限的網址原樣送出，由後端說太長', 'avatar_url', `https://example.com/${'a'.repeat(3000)}`],
] as const)('%s', async (_name, field, value) => {
  render(<GeneralTab />);
  const input = screen.getByDisplayValue(user[field]);
  // 瀏覽器會照 maxLength 默默切掉貼上的後半段，存檔還說成功：欄位上不放
  expect(input).not.toHaveAttribute('maxlength');
  fireEvent.change(input, { target: { value } });
  fireEvent.click(screen.getByRole('button', { name: '儲存個人資料' }));
  await waitFor(() => expect(updateOwnProfile).toHaveBeenCalledWith({ [field]: value }));
});
