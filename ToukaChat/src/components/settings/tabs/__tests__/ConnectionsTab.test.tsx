import { describe, it, expect, vi, beforeEach, onTestFinished } from 'vitest';
import { act, render, screen, fireEvent } from '@testing-library/react';
import React from 'react';
import { ConnectionsTab } from '../ConnectionsTab';

// Mock hook
const mockUseConnectionSettings = {
    connections: [
        { id: "conn-1", name: "Alpha", url: "http://alpha", enabled: true, protocol: "openai" },
        { id: "conn-2", name: "Beta", url: "http://beta", enabled: false, protocol: "anthropic" }
    ],
    connectionStatus: { "conn-1": "ok" },
    loadProblem: null as string | null,
    fetchConnections: vi.fn(),
    fetchConnectionStatus: vi.fn(),
    testConnection: vi.fn(),
    saveConnections: vi.fn(),
    addConnection: vi.fn(),
    removeConnection: vi.fn(),
    updateConnection: vi.fn()
};

vi.mock('@/hooks/settings/useConnectionSettings', () => ({
    useConnectionSettings: () => mockUseConnectionSettings
}));

// 刪除連線改走確認框：此處自動確認，沿用既有「點刪即刪」斷言。
vi.mock('@/hooks/useConfirmToast', () => ({
    useConfirmToast: () => ({
        confirmToast: (_m: string, onConfirm: () => void) => { onConfirm(); },
    }),
}));

describe('ConnectionsTab (Baseline)', () => {
    beforeEach(() => {
        vi.clearAllMocks();
    });

    it('設定檔讀不出來：說明原因，修好後可以重讀（ADR-0361）', () => {
        const { connections } = mockUseConnectionSettings;
        Object.assign(mockUseConnectionSettings, { loadProblem: '「connections.json」的內容讀不懂', connections: [] });
        render(<ConnectionsTab isSystemRefreshing={false} onRefresh={() => {}} />);
        Object.assign(mockUseConnectionSettings, { loadProblem: null, connections });
        expect(screen.queryByText('尚未建立任何連線來源。')).toBeNull(); // 不能讓人以為設定不見了
        expect(screen.getByRole('alert')).toHaveTextContent('「connections.json」的內容讀不懂');
        mockUseConnectionSettings.fetchConnections.mockClear();

        fireEvent.click(screen.getByRole('button', { name: '重新讀取' }));

        expect(mockUseConnectionSettings.fetchConnections).toHaveBeenCalledTimes(1);
    });

    describe('編輯時的說明和存檔會做的事一致：會換後端就說換後端', () => {
        const SWITCHES = '存檔會換後端並登出';
        const KEEPS = '存著的網址和金鑰都不會變';
        const NEEDED = '請填新網址要用的金鑰';
        const NEW_URL = 'http://new.lan:8000';
        const entry = (name: string, over: object = {}) => ({
            id: `conn-${name}`, name, url: `http://${name.toLowerCase()}.lan:8000`,
            enabled: true, protocol: 'openai', provider: 'proxy', apiKey: '••••••••', ...over,
        });
        const [home, office] = [entry('Home'), entry('Office')];
        const relay = entry('Relay', { provider: 'openai' });
        const old = entry('Old', { id: 'proxy', provider: undefined });

        it.each([
            ['正在連的那一筆換網址', [home, office], 'Home', { url: NEW_URL }, SWITCHES],
            ['它原本沒有存金鑰', [{ ...home, apiKey: '' }], 'Home', { url: NEW_URL }, SWITCHES],
            ['只差 /v1', [home, office], 'Home', { url: `${home.url}/v1` }, KEEPS],
            ['它換成別的供應商，由另一筆 Proxy 接手', [home, office], 'Home', { provider: /LiteLLM/ }, SWITCHES],
            ['它換成別的供應商，沒有別的 Proxy', [home], 'Home', { provider: /LiteLLM/, url: NEW_URL }, SWITCHES],
            ['id 是 proxy、沒有供應商的舊資料', [old, office], 'Old', { url: NEW_URL }, SWITCHES],
            ['別的供應商改成 Proxy，排在前面就接手', [relay, home], 'Relay', { provider: /Touka/ }, SWITCHES],
            ['別的供應商改成 Proxy，排在後面', [home, relay], 'Relay', { provider: /Touka/, url: NEW_URL }, NEEDED],
            ['停用的改成 Proxy', [{ ...relay, enabled: false }, home], 'Relay', { provider: /Touka/, url: NEW_URL }, NEEDED],
            ['不是正在連的那一筆', [home, office], 'Office', { url: NEW_URL }, KEEPS],
            ['id 是 proxy、供應商是 custom 的舊資料，不是正在連的那一筆', [home, { ...old, provider: 'custom' }], 'Old', { url: NEW_URL }, KEEPS],
            ['同上，還換了供應商', [home, { ...old, provider: 'custom' }], 'Old', { provider: /LiteLLM/, url: NEW_URL }, NEEDED],
        ] as const)('%s', (_name, conns, name, change: { url?: string; provider?: RegExp }, expected) => {
            const { connections } = mockUseConnectionSettings;
            Object.assign(mockUseConnectionSettings, { connections: conns });
            window.localStorage.setItem('touka_connections', JSON.stringify(conns));
            onTestFinished(() => {
                Object.assign(mockUseConnectionSettings, { connections });
                window.localStorage.clear();
            });
            const shown = () => [SWITCHES, KEEPS, NEEDED].filter(hint => screen.queryByText(new RegExp(hint)));
            render(<ConnectionsTab isSystemRefreshing={false} onRefresh={() => {}} />);
            expect(shown()).toEqual([]); // 新增表單不說
            fireEvent.click(screen.getByRole('button', { name: `編輯連線 ${name}` }));
            expect(shown()).toEqual([]);

            if (change.provider) {
                Element.prototype.scrollIntoView = vi.fn();
                fireEvent.keyDown(screen.getAllByRole('combobox')[0], { key: 'Enter' });
                fireEvent.keyDown(screen.getByRole('option', { name: change.provider }), { key: 'Enter' });
            }
            const { url } = conns.find(c => c.name === name)!;
            if (change.url) fireEvent.change(screen.getByDisplayValue(url), { target: { value: change.url } });

            expect(shown()).toEqual([expected]);
            expect(screen.queryByText(/保留現有金鑰/)).toBeNull(); // 不能一邊說保留、一邊說要再填
        });
    });

    it('「刷新系統資訊」也重讀這一頁，錯誤才會消失（ADR-0361）', () => {
        const onRefresh = vi.fn();
        render(<ConnectionsTab isSystemRefreshing={false} onRefresh={onRefresh} />);
        mockUseConnectionSettings.fetchConnections.mockClear();
        fireEvent.click(screen.getByRole('button', { name: '刷新系統資訊' }));
        expect(onRefresh).toHaveBeenCalledTimes(1);
        expect(mockUseConnectionSettings.fetchConnections).toHaveBeenCalledTimes(1);
    });

    it('renders existing connections', () => {
        render(<ConnectionsTab isSystemRefreshing={false} onRefresh={() => {}} />);
        expect(screen.getAllByText(/Alpha/i)).not.toHaveLength(0);
        expect(screen.getAllByText(/Beta/i)).not.toHaveLength(0);
        expect(screen.getAllByText(/http:\/\/alpha/i)).not.toHaveLength(0);
    });

    it('triggers saveConnections when toggling enabled state', () => {
        render(<ConnectionsTab isSystemRefreshing={false} onRefresh={() => {}} />);
        const checkboxes = screen.getAllByRole('checkbox');
        fireEvent.click(checkboxes[0]);
        expect(mockUseConnectionSettings.saveConnections).toHaveBeenCalled();
    });

    it('triggers addConnection when submitting the form', () => {
        render(<ConnectionsTab isSystemRefreshing={false} onRefresh={() => {}} />);
        
        const inputs = screen.getAllByRole('textbox');
        // inputs[0]: name, inputs[1]: url
        fireEvent.change(inputs[0], { target: { value: 'Gamma' } });
        fireEvent.change(inputs[1], { target: { value: 'http://gamma' } });
        
        const addBtn = screen.getByRole('button', { name: /新增連線/i });
        fireEvent.click(addBtn);
        
        expect(mockUseConnectionSettings.addConnection).toHaveBeenCalledWith(expect.objectContaining({
            name: 'Gamma',
            url: 'http://gamma'
        }));
    });

    it('triggers removeConnection when clicking delete', () => {
        render(<ConnectionsTab isSystemRefreshing={false} onRefresh={() => {}} />);
        // 以 aria-label 精準鎖定刪除鈕（避免與新增的編輯鈕混淆）
        const removeBtn = screen.getAllByRole('button', { name: /移除連線/i })[0];
        fireEvent.click(removeBtn);
        expect(mockUseConnectionSettings.removeConnection).toHaveBeenCalledWith('conn-1');
    });

    it('enters edit mode (form shows editing badge) when clicking edit', () => {
        render(<ConnectionsTab isSystemRefreshing={false} onRefresh={() => {}} />);
        const editBtn = screen.getAllByRole('button', { name: /編輯連線/i })[0];
        fireEvent.click(editBtn);
        // 表單切換為編輯模式，標題顯示「編輯中：…」
        expect(screen.getByText(/編輯中/)).toBeDefined();
    });

    describe('編輯後按儲存：等結果，成功才關表單', () => {
        const KEY = 'key-typed-in-the-form';
        const keyInput = () => document.querySelector<HTMLInputElement>('input[type="password"]');
        /** 改 Alpha 的名稱與金鑰後按儲存；回傳「後端回了」。 */
        function saveAlpha(): (saved: boolean) => Promise<void> {
            let answer: (saved: boolean) => void = () => {};
            mockUseConnectionSettings.updateConnection.mockImplementation(
                () => new Promise<boolean>(resolve => { answer = resolve; }));
            render(<ConnectionsTab isSystemRefreshing={false} onRefresh={() => {}} />);
            fireEvent.click(screen.getAllByRole('button', { name: /編輯連線/i })[0]);
            fireEvent.change(screen.getAllByRole('textbox')[0], { target: { value: 'Alpha 2' } });
            fireEvent.click(screen.getByRole('checkbox', { name: '更換 API Key' }));
            fireEvent.change(keyInput()!, { target: { value: KEY } });
            fireEvent.click(screen.getByRole('button', { name: '儲存變更' }));
            return async saved => { await act(async () => { answer(saved); }); };
        }

        it('失敗：表單還在，剛打的內容沒掉', async () => {
            const backendSays = saveAlpha();
            expect(screen.getByText(/編輯中/)).toBeDefined(); // 還沒有結果，不能先關
            await backendSays(false);
            expect(screen.getByText(/編輯中/)).toBeDefined();
            expect(screen.getByDisplayValue('Alpha 2')).toBeDefined();
            expect(keyInput()?.value).toBe(KEY);
        });

        it('成功：表單關掉，金鑰不留著', async () => {
            const backendSays = saveAlpha();
            await backendSays(true);
            expect(screen.queryByText(/編輯中/)).toBeNull();
            expect(keyInput()?.value).toBe('');
        });

        it('等的時候改去編輯另一條：先前那條存好了，不會關掉現在這條', async () => {
            const backendSays = saveAlpha();
            fireEvent.click(screen.getAllByRole('button', { name: /編輯連線/i })[1]);
            await backendSays(true);
            expect(screen.getByText(/編輯中.*Beta/)).toBeDefined();
        });
    });

    it('displays refreshing state on system info button', () => {
        render(<ConnectionsTab isSystemRefreshing={true} onRefresh={() => {}} />);
        expect(screen.getByText(/更新中.../i)).toBeDefined();
    });
});
