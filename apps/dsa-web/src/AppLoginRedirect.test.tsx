import { fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import App from './App';
import { authApi } from './api/auth';
import { UI_LANGUAGE_STORAGE_KEY } from './utils/uiLanguage';

// 只 mock HTTP 边界：AuthProvider/LoginPage/AppContent 守卫全部真实渲染。
vi.mock('./api/auth', () => ({
  authApi: {
    getStatus: vi.fn(),
    login: vi.fn(),
    updateSettings: vi.fn(),
    changePassword: vi.fn(),
    logout: vi.fn(),
  },
}));

vi.mock('./pages/FundamentalsPage', () => ({
  default: () => <div data-testid="fundamentals-page">Fundamentals</div>,
}));

vi.mock('./pages/HomePage', () => ({
  default: () => <div data-testid="home-page">Home</div>,
}));

const lockedStatus = {
  authEnabled: true,
  loggedIn: false,
  passwordSet: true,
  setupState: 'enabled' as const,
};

const unlockedStatus = { ...lockedStatus, loggedIn: true };

// 真实 AuthContext 时序：login() 成功后重新 fetchStatus，此时才翻转为已登录。
function statusFlipsAfterLogin() {
  vi.mocked(authApi.getStatus).mockImplementation(
    async () => (vi.mocked(authApi.login).mock.calls.length > 0 ? unlockedStatus : lockedStatus),
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  window.history.pushState({}, '', '/');
  localStorage.setItem(UI_LANGUAGE_STORAGE_KEY, 'zh');
  vi.mocked(authApi.login).mockResolvedValue(undefined);
  vi.mocked(authApi.getStatus).mockResolvedValue({ ...lockedStatus });
});

describe('post-login redirect routing (issue #124)', () => {
  it('lands on the fundamentals report linked from a PDF after login', async () => {
    // PDF 固定版本入口：未登录会话直达 /fundamentals?report=fd_xxx
    window.history.pushState({}, '', '/fundamentals?report=fd_202612091200');
    statusFlipsAfterLogin();

    render(<App />);

    // 先被守卫送登录页并携带原目标（含查询串）
    expect(await screen.findByLabelText('登录密码')).toBeInTheDocument();
    expect(window.location.pathname).toBe('/login');
    expect(window.location.search).toBe('?redirect=%2Ffundamentals%3Freport%3Dfd_202612091200');

    fireEvent.change(screen.getByLabelText('登录密码'), { target: { value: 'passwd6' } });
    fireEvent.click(screen.getByRole('button', { name: '授权进入工作台' }));

    // 登录成功后由 AppContent 守卫统一跳回固定版本正文（不再落首页）
    expect(await screen.findByTestId('fundamentals-page')).toBeInTheDocument();
    expect(window.location.pathname).toBe('/fundamentals');
    expect(window.location.search).toBe('?report=fd_202612091200');
  });

  it('falls back to home when the redirect resolves off-origin', async () => {
    window.history.pushState({}, '', '/login?redirect=//evil.example.com');
    statusFlipsAfterLogin();

    render(<App />);

    expect(await screen.findByLabelText('登录密码')).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText('登录密码'), { target: { value: 'passwd6' } });
    fireEvent.click(screen.getByRole('button', { name: '授权进入工作台' }));

    expect(await screen.findByTestId('home-page')).toBeInTheDocument();
    expect(window.location.pathname).toBe('/');
    expect(window.location.hostname).not.toBe('evil.example.com');
  });

  it('routes an already-authenticated visitor straight to the linked report', async () => {
    // 已登录用户打开保存/转发链接：无需再登录，守卫直达该版本
    window.history.pushState({}, '', '/login?redirect=%2Ffundamentals%3Freport%3Dfd_202612091200');
    vi.mocked(authApi.getStatus).mockResolvedValue({ ...unlockedStatus });

    render(<App />);

    expect(await screen.findByTestId('fundamentals-page')).toBeInTheDocument();
    expect(window.location.pathname).toBe('/fundamentals');
    expect(window.location.search).toBe('?report=fd_202612091200');
  });
});
