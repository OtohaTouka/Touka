'use client';

import { createContext, useContext, useEffect, useRef, useState, useCallback, ReactNode } from 'react';
import { useRouter } from 'next/navigation';
import { toast } from 'sonner';
import { authService, AuthRequestError, safeAuthError } from '../lib/api/authService';
import { User } from '../lib/types';
import {
  getActiveProxyUrl,
  fetchTouka,
  getAccessToken,
  setAccessToken as storeToken,
  clearAccessToken,
  setSessionExpiredHandler,
  markHasLoggedIn,
  getCredentialGeneration,
  captureRequestScope,
  subscribeCredentialScope,
  logoutTouka,
  logoutEverywhereTouka,
  CONNECTIONS_STORAGE_KEY,
  type LogoutEverywhereOutcome,
} from '../lib/connections';
import { settleLoopbackHost } from '../lib/canonical_host';
import { CONFIG } from '../lib/config';
import { logSSOTError } from '../lib/error_handler';
import i18n from '../lib/i18n';

interface AuthContextType {
  isAuthenticated: boolean;
  isLoading: boolean;
  accessToken: string | null;
  user: User | null;
  login: (email: string, password: string) => Promise<void>;
  /** 只登出這一處（ADR-0336）；一律清本機、回登入頁。 */
  logout: () => Promise<void>;
  /** 登出所有地方（ADR-0336）；只有這次真的清了卡（成功，或這處本來就失效）才回登入頁，結果留在 logoutNotice。 */
  logoutEverywhere: () => Promise<LogoutEverywhereOutcome>;
  /** 回到登入頁時要顯示的「登出所有地方」結果；提示元件會隨畫面卸載，所以由登入頁自己顯示（ADR-0297 決定 8）。 */
  logoutNotice: LogoutNotice | null;
  refreshUser: () => Promise<void>;
}

interface AuthOperation {
  controller: AbortController;
  proxyUrl: string;
  epoch: number;
}

const AuthContext = createContext<AuthContextType | undefined>(undefined);
const record = (value: unknown): value is Record<string, unknown> =>
  typeof value === 'object' && value !== null && !Array.isArray(value);

function validProfile(value: unknown, principal: string | undefined): value is User {
  if (!record(value) || typeof value.id !== 'string' || !value.id ||
      typeof value.email !== 'string' || principal !== `access:${value.id}`) return false;
  if (['role', 'status'].some(key => value[key] !== undefined && typeof value[key] !== 'string')) return false;
  if (['display_name', 'avatar_url', 'bio'].some(key =>
    value[key] !== undefined && value[key] !== null && typeof value[key] !== 'string')) return false;
  if (['refresh_token_exp', 'last_active_at', 'created_at'].some(key =>
    value[key] !== undefined && value[key] !== null &&
    (typeof value[key] !== 'number' || !Number.isSafeInteger(value[key])))) return false;
  return value.owned_agents === undefined ||
    (Array.isArray(value.owned_agents) && value.owned_agents.every(id => typeof id === 'string'));
}

/** 登入頁要說的「登出所有地方」結果：everywhere＝已登出所有地方；stale＝這處本來就失效，沒能確認其他地方。 */
export type LogoutNotice = 'everywhere' | 'stale';

export const AuthProvider = ({ children }: { children: ReactNode }) => {
  const [isAuthenticated, setIsAuthenticated] = useState(false);
  const [isLoading, setIsLoading] = useState(true);
  const [accessToken, setAccessToken] = useState<string | null>(null);
  const [user, setUser] = useState<User | null>(null);
  const [logoutNotice, setLogoutNotice] = useState<LogoutNotice | null>(null);
  const router = useRouter();
  const active = useRef<AuthOperation | null>(null);
  const ownCardWrite = useRef(false);

  const beginOperation = useCallback((): AuthOperation => {
    active.current?.controller.abort();
    const operation = {
      controller: new AbortController(),
      proxyUrl: getActiveProxyUrl(),
      epoch: getCredentialGeneration(),
    };
    active.current = operation;
    return operation;
  }, []);
  const current = useCallback((operation: AuthOperation) =>
    active.current === operation && !operation.controller.signal.aborted &&
    operation.proxyUrl === getActiveProxyUrl() && operation.epoch === getCredentialGeneration(), []);
  const requireCurrent = useCallback((operation: AuthOperation) => {
    if (!current(operation)) throw new DOMException('Authentication operation changed', 'AbortError');
  }, [current]);
  const writeCard = useCallback((operation: AuthOperation, write: () => void) => {
    requireCurrent(operation);
    ownCardWrite.current = true;
    try {
      write();
      operation.epoch = getCredentialGeneration();
    } finally {
      ownCardWrite.current = false;
    }
  }, [requireCurrent]);
  const clearView = useCallback(() => {
    setAccessToken(null);
    setUser(null);
    setIsAuthenticated(false);
  }, []);
  const fetchUserProfile = useCallback(async (operation: AuthOperation): Promise<User> => {
    try {
      requireCurrent(operation);
      const scope = captureRequestScope();
      if (!scope) throw new AuthRequestError('AUTH_PROFILE_FETCH_FAILED');
      const res = await fetchTouka(operation.proxyUrl, '/v1/auth/me', {
        signal: operation.controller.signal,
        nonStreaming: true,
        requestScope: scope,
        credentialEpoch: operation.epoch,
      });
      requireCurrent(operation);
      if (!res.ok) throw new AuthRequestError('AUTH_PROFILE_FETCH_FAILED');
      const body: unknown = await res.json();
      requireCurrent(operation);
      if (!validProfile(body, scope.authenticatedPrincipalId)) throw new AuthRequestError('AUTH_PROFILE_FETCH_FAILED');
      return body;
    } catch (error) {
      requireCurrent(operation);
      if (error instanceof DOMException && error.name === 'AbortError') throw error;
      throw new AuthRequestError('AUTH_PROFILE_FETCH_FAILED');
    }
  }, [requireCurrent]);

  useEffect(() => {
    setSessionExpiredHandler(() => {
      active.current?.controller.abort();
      active.current = null;
      clearAccessToken();
      clearView();
      setLogoutNotice(null);
      setIsLoading(false);
      toast.warning(i18n.t('error.auth.session_expired'));
      router.push('/login');
    });
    return () => setSessionExpiredHandler(null);
  }, [router, clearView]);

  const authSettledRef = useRef(false);
  useEffect(() => {
    if (!authSettledRef.current) {
      authSettledRef.current = true;
      return;
    }
    window.dispatchEvent(new Event('touka_auth_changed'));
  }, [isAuthenticated]);

  useEffect(() => {
    let proxyUrl = getActiveProxyUrl();
    const invalidate = () => {
      if (ownCardWrite.current) return;
      active.current?.controller.abort();
      active.current = null;
      clearView();
      setIsLoading(false);
    };
    const changeOrigin = () => {
      const nextUrl = getActiveProxyUrl();
      if (nextUrl === proxyUrl) return;
      // 換網址等於登出舊後端的所有地方（ADR-0297）。設定頁的流程已經先登出（沒卡）；別的分頁與舊頁走到這裡。
      if (getAccessToken()) void logoutTouka(proxyUrl, undefined, 'everywhere');
      proxyUrl = nextUrl;
      invalidate();
      setLogoutNotice(null);
      clearAccessToken();
    };
    const onStorage = (event: StorageEvent) => {
      if (event.key === CONNECTIONS_STORAGE_KEY || event.key === null) changeOrigin();
    };
    const unsubscribe = subscribeCredentialScope(invalidate);
    window.addEventListener('touka_connections_updated', changeOrigin);
    window.addEventListener('storage', onStorage);
    const initAuth = async () => {
      // 網頁和後端的本機名字不一致時先換成後端的名字，續期卡才存得下；換頁中不續期、保持載入中。
      if (settleLoopbackHost(proxyUrl, CONFIG.PROXY_URL)) return;
      const operation = beginOperation();
      try {
        const data = await authService.refresh({
          proxyUrl: operation.proxyUrl,
          signal: operation.controller.signal,
          credentialEpoch: operation.epoch,
        });
        requireCurrent(operation);
        writeCard(operation, () => storeToken(data.access_token, operation.proxyUrl));
        const profile = await fetchUserProfile(operation);
        requireCurrent(operation);
        setAccessToken(getAccessToken());
        setUser(profile);
        setIsAuthenticated(true);
        markHasLoggedIn();
      } catch {
        if (current(operation)) {
          writeCard(operation, clearAccessToken);
          clearView();
        }
      } finally {
        if (current(operation)) setIsLoading(false);
      }
    };
    void initAuth();
    return () => {
      active.current?.controller.abort();
      active.current = null;
      unsubscribe();
      window.removeEventListener('touka_connections_updated', changeOrigin);
      window.removeEventListener('storage', onStorage);
    };
  }, [beginOperation, current, requireCurrent, writeCard, fetchUserProfile, clearView]);

  const login = async (email: string, password: string) => {
    const operation = beginOperation();
    writeCard(operation, () => clearAccessToken());
    setAccessToken(null);
    setUser(null);
    setIsAuthenticated(false);
    setIsLoading(false);
    try {
      const data = await authService.login(email, password, {
        proxyUrl: operation.proxyUrl,
        signal: operation.controller.signal,
        credentialEpoch: operation.epoch,
      });
      requireCurrent(operation);
      writeCard(operation, () => storeToken(data.access_token, operation.proxyUrl));
      const profile = await fetchUserProfile(operation);
      requireCurrent(operation);
      setAccessToken(getAccessToken());
      setUser(profile);
      setIsAuthenticated(true);
      // 登入成功才清「登出所有地方」的結果：打錯密碼時說明要留著（它正是叫人重新登入再按一次）
      setLogoutNotice(null);
      markHasLoggedIn();
    } catch (error) {
      if (!current(operation)) throw new DOMException('Authentication operation changed', 'AbortError');
      writeCard(operation, () => clearAccessToken());
      clearView();
      if (error instanceof DOMException && error.name === 'AbortError') throw error;
      throw safeAuthError(error);
    }
  };

  const logout = async () => {
    setLogoutNotice(null);
    const operation = beginOperation();
    // Capture the old card before invalidation; late completion cannot clear a new card.
    const pending = logoutTouka();
    writeCard(operation, () => clearAccessToken());
    setAccessToken(null);
    setUser(null);
    setIsAuthenticated(false);
    setIsLoading(false);
    try {
      await pending;
    } catch (error) {
      if (current(operation)) logSSOTError(safeAuthError(error), 'AuthContext:logout');
    } finally {
      if (current(operation)) router.push('/login');
    }
  };

  const logoutEverywhere = async (): Promise<LogoutEverywhereOutcome> => {
    const { outcome, cleared } = await logoutEverywhereTouka();
    // 沒成功就留在原畫面：其他地方都還登入著，讓使用者看到提示、再試或改密碼。
    // 送出中別的動作先動了卡（重新登入、登出、換後端）也不跟進，不中止那之後開始的操作。
    if (!cleared) return outcome;
    // 清卡時 invalidate 已中止進行中的操作；提示元件會隨畫面卸載，結果留給登入頁顯示。
    setLogoutNotice(outcome === 'revoked' ? 'everywhere' : 'stale');
    clearView();
    setIsLoading(false);
    router.push('/login');
    return outcome;
  };

  const refreshUser = async () => {
    if (!getAccessToken() || !isAuthenticated) return;
    const operation = beginOperation();
    try {
      const profile = await fetchUserProfile(operation);
      if (current(operation)) {
        setAccessToken(getAccessToken());
        setUser(profile);
      }
    } catch (error) {
      if (current(operation)) logSSOTError(safeAuthError(error), 'AuthContext:refreshUser');
    }
  };
  return <AuthContext.Provider value={{ isAuthenticated, isLoading, accessToken, user, login, logout, logoutEverywhere, logoutNotice, refreshUser }}>{children}</AuthContext.Provider>;
};

export const useAuth = () => {
  const context = useContext(AuthContext);
  if (context === undefined) throw new Error('useAuth must be used within an AuthProvider');
  return context;
};
