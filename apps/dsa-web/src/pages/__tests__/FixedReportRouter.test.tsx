// 固定版本入口的路由行为（issue #125 复审）：真 MemoryRouter 串连 URL 变化、
// 清参/浏览器返回、历史选择与迟到响应的意图收敛。供应商/后端边界用 apiClient
// mock；页面交互走真实组件逻辑与真实路由历史。
import { render, screen, waitFor, fireEvent, act } from '@testing-library/react';
import { MemoryRouter, Routes, Route, Link, useLocation, useSearchParams } from 'react-router-dom';
import { describe, expect, it, vi, beforeEach } from 'vitest';

const postMock = vi.hoisted(() => vi.fn());
const getMock = vi.hoisted(() => vi.fn());
const deleteMock = vi.hoisted(() => vi.fn());

vi.mock('../../api', () => ({
  default: { post: postMock, get: getMock, delete: deleteMock },
}));
vi.mock('../../utils/constants', () => ({ API_BASE_URL: 'http://api.example.com' }));
vi.mock('../../components/StockAutocomplete/StockAutocomplete', () => ({
  StockAutocomplete: ({ onSubmit }: { onSubmit: (code: string, name?: string) => void }) => (
    <button type="button" onClick={() => onSubmit('600519', '贵州茅台')}>mock-select-stock</button>
  ),
}));
vi.mock('../../components/report/ReportMarkdownBody', () => ({
  ReportMarkdownBody: ({ content }: { content: string }) => (
    <div data-testid="report-markdown">{content}</div>
  ),
}));

import SectorAnalysisPage from '../SectorAnalysisPage';
import FundamentalsPage from '../FundamentalsPage';
import FinancialAnalysisPage from '../FinancialAnalysisPage';

const HISTORY_URL = '/api/v1/sector-analysis/reports';
const ID_A = 'sa_202611010900';
const ID_B = 'sa_202611051200';

function axiosError(status: number, data: unknown = {}): Error & { response?: unknown; isAxiosError?: boolean } {
  const err = new Error(`Request failed with status code ${status}`) as Error & { response?: unknown; isAxiosError?: boolean };
  err.response = { status, data };
  err.isAxiosError = true;
  return err;
}

// URL 驱动按钮：模拟浏览器导航（清参=Back/返回模块、设参=深研固定入口）
function NavHarness({ page }: { page: React.ReactNode }) {
  const [, setSearchParams] = useSearchParams();
  return (
    <>
      <button type="button" onClick={() => setSearchParams({})}>nav-clear</button>
      <button type="button" onClick={() => setSearchParams({ report: ID_A })}>nav-a</button>
      {page}
    </>
  );
}

function renderAt(initialUrl: string) {
  return render(
    <MemoryRouter initialEntries={[initialUrl]}>
      <NavHarness page={<SectorAnalysisPage />} />
    </MemoryRouter>,
  );
}

const detailOf = (id: string, markdown: string) => ({
  data: { success: true, data: { id, markdown, stock_name: '贵州茅台', analysis_json: null } },
});

beforeEach(() => {
  vi.clearAllMocks();
  // 首次 loadHistory 即有历史 B（抽屉打开后不重载，历史来自挂载时的读取）
  getMock.mockImplementation((url: string) => {
    if (url === HISTORY_URL) {
      return Promise.resolve({ data: { success: true, data: [{ id: ID_B, stock_code: '600519', stock_name: '贵州茅台', created_at: '2026-11-05T12:00:00' }], total: 1 } });
    }
    if (url.endsWith(ID_A)) return Promise.resolve(detailOf(ID_A, 'A 正文'));
    if (url.endsWith(ID_B)) return Promise.resolve(detailOf(ID_B, 'B 正文'));
    return Promise.reject(axiosError(404));
  });
});

describe('fixed report param routing', () => {
  it('opens the URL-fixed version on mount', async () => {
    renderAt(`/sector-analysis?report=${ID_A}`);
    await waitFor(() => expect(screen.getByTestId('report-markdown')).toHaveTextContent('A 正文'));
    expect(getMock).toHaveBeenCalledWith(`/api/v1/sector-analysis/reports/${ID_A}`);
  });

  it('invalidates an in-flight fixed load when navigating back to the plain module', async () => {
    let resolveA!: (value: unknown) => void;
    getMock.mockImplementation((url: string) => {
      if (url === HISTORY_URL) return Promise.resolve({ data: { success: true, data: [], total: 0 } });
      if (url.endsWith(ID_A)) return new Promise((done) => { resolveA = done; });
      if (url.endsWith(ID_B)) return Promise.resolve(detailOf(ID_B, 'B 正文'));
      return Promise.reject(axiosError(404));
    });
    renderAt(`/sector-analysis?report=${ID_A}`);
    fireEvent.click(screen.getByText('nav-clear')); // 浏览器返回：URL 清参
    resolveA(detailOf(ID_A, 'A 正文'));
    // 迟到的 A 不写入：URL 已回普通模块态，正文保持默认视图
    await waitFor(() => {
      expect(screen.queryByTestId('report-markdown')).toBeNull();
    });
    expect(screen.queryByText('A 正文')).not.toBeInTheDocument();
  });

  it('clears the stale report param when picking history and does not reopen it', async () => {
    const historyWithB = { data: { success: true, data: [{ id: ID_B, stock_code: '600519', stock_name: '贵州茅台', created_at: '2026-11-05T12:00:00' }], total: 1 } };
    renderAt(`/sector-analysis?report=${ID_A}`);
    await waitFor(() => expect(screen.getByTestId('report-markdown')).toHaveTextContent('A 正文'));
    getMock.mockImplementation((url: string) => {
      if (url === HISTORY_URL) return Promise.resolve(historyWithB);
      if (url.endsWith(ID_B)) return Promise.resolve(detailOf(ID_B, 'B 正文'));
      if (url.endsWith(ID_A)) return Promise.resolve(detailOf(ID_A, 'A 正文'));
      return Promise.reject(axiosError(404));
    });
    fireEvent.click(screen.getByRole('button', { name: /历史报告/ })); // 打开移动历史抽屉
    const historyButtons = await screen.findAllByText('贵州茅台'); // 桌面侧栏 + 移动抽屉同现
    const aCallsBefore = getMock.mock.calls.filter(([url]) => String(url).endsWith(ID_A)).length;
    fireEvent.click(historyButtons[0]); // 从固定页选历史 B
    await waitFor(() => expect(screen.getByTestId('report-markdown')).toHaveTextContent('B 正文'));
    // URL 已清（普通模块态）；清参后的重载不重开 A
    expect(getMock.mock.calls.filter(([url]) => String(url).endsWith(ID_A)).length).toBe(aCallsBefore);
  });

  it('a slow fixed load cannot override a newer selection', async () => {
    let resolveA!: (value: unknown) => void;
    const historyWithB = { data: { success: true, data: [{ id: ID_B, stock_code: '600519', stock_name: '贵州茅台', created_at: '2026-11-05T12:00:00' }], total: 1 } };
    getMock.mockImplementation((url: string) => {
      if (url === HISTORY_URL) return Promise.resolve(historyWithB);
      if (url.endsWith(ID_A)) return new Promise((done) => { resolveA = done; });
      if (url.endsWith(ID_B)) return Promise.resolve(detailOf(ID_B, 'B 正文'));
      return Promise.reject(axiosError(404));
    });
    renderAt('/sector-analysis');
    const historyButtons = await screen.findAllByText('贵州茅台'); // 桌面侧栏 + 移动抽屉同现
    fireEvent.click(screen.getByText('nav-a')); // URL 指向 A（在途慢请求）
    fireEvent.click(historyButtons[0]); // 用户随即选历史 B（新意图）
    await waitFor(() => expect(screen.getByTestId('report-markdown')).toHaveTextContent('B 正文'));
    resolveA(detailOf(ID_A, 'A 正文'));
    await waitFor(() => {
      // 迟到的 A 不覆盖已显示的 B
      expect(screen.getByTestId('report-markdown')).toHaveTextContent('B 正文');
    });
  });

  it('distinguishes 404 (missing version) from server failure on fixed open', async () => {
    getMock.mockImplementation((url: string) => {
      if (url === HISTORY_URL) return Promise.resolve({ data: { success: true, data: [], total: 0 } });
      if (url.endsWith(ID_A)) return Promise.reject(axiosError(500, { error: 'http_error', message: '内部错误' }));
      return Promise.reject(axiosError(404));
    });
    renderAt(`/sector-analysis?report=${ID_A}`);
    // 服务故障：经页面既有 API 错误解析展示服务端原文（不冒充版本已删除），
    // URL 保留供重试
    await waitFor(() => {
      expect(screen.getByRole('alert')).toHaveTextContent('报告详情打开失败：内部错误');
    });
    expect(screen.getByRole('alert')).not.toHaveTextContent('该版本已删除或不可用');
  });

  it('a stale generation failure cannot override a newer selection', async () => {
    let rejectPost!: (value: unknown) => void;
    postMock.mockReturnValue(new Promise((_done, reject) => { rejectPost = reject; }));
    getMock.mockImplementation((url: string) => {
      if (url === HISTORY_URL) return Promise.resolve({ data: { success: true, data: [], total: 0 } });
      if (url.endsWith(ID_A)) return Promise.resolve(detailOf(ID_A, 'A 正文'));
      return Promise.reject(axiosError(404));
    });
    renderAt('/sector-analysis');
    fireEvent.click(screen.getByText('mock-select-stock'));
    fireEvent.click(screen.getByRole('button', { name: /生成报告/ }));
    // 生成在途时经真实有效导航切换意图（深研固定入口 A）：新意图使旧生成
    // 回调过期；等待旧请求结算后核对实际所有权（A 正文渲染、失败提示不覆盖）
    fireEvent.click(screen.getByText('nav-a'));
    rejectPost(new Error('boom'));
    await waitFor(() => expect(screen.getByTestId('report-markdown')).toHaveTextContent('A 正文'));
    const alertText = screen.queryByRole('alert')?.textContent ?? '';
    expect(alertText).not.toContain('生成失败');
  });
});

describe('fixed report error recovery', () => {
  it('a later readable history selection clears the stale 404 message', async () => {
    // 复审反例：404 提示残留——先打开已删除版本（提示出现），再选可读的
    // 同股另一版本：正文/下载换成新档且旧提示被新选择的所有权清掉
    getMock.mockImplementation((url: string) => {
      if (url === HISTORY_URL) {
        return Promise.resolve({ data: { success: true, data: [{ id: ID_B, stock_code: '600519', stock_name: '贵州茅台', created_at: '2026-11-05T12:00:00' }], total: 1 } });
      }
      if (url.endsWith(ID_B)) return Promise.resolve(detailOf(ID_B, 'B 正文'));
      return Promise.reject(axiosError(404));
    });
    renderAt(`/sector-analysis?report=${ID_A}`); // A 已删除 → 404
    await waitFor(() => {
      expect(screen.getByRole('alert')).toHaveTextContent('该版本已删除或不可用，已回到板块分析模块');
    });
    fireEvent.click(screen.getByRole('button', { name: /历史报告/ }));
    const historyButtons = await screen.findAllByText('贵州茅台');
    fireEvent.click(historyButtons[0]); // 选可读的 B
    await waitFor(() => expect(screen.getByTestId('report-markdown')).toHaveTextContent('B 正文'));
    // 旧 404 提示随新有效选择清除（不与 B 正文并存）
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('a server 500 keeps the concrete archive reason distinct from deletion', async () => {
    // 真实错误信封：板块 500 的 message 写明存档缺失/不可读——文案与
    // 版本删除（404）不同
    getMock.mockImplementation((url: string) => {
      if (url === HISTORY_URL) return Promise.resolve({ data: { success: true, data: [], total: 0 } });
      return Promise.reject(axiosError(500, { error: 'http_error', message: '报告存档文件缺失或不可读（存档不完整），详情不可用；可尝试直接下载或删除该记录' }));
    });
    renderAt(`/sector-analysis?report=${ID_A}`);
    await waitFor(() => {
      expect(screen.getByRole('alert')).toHaveTextContent('报告详情打开失败：报告存档文件缺失或不可读（存档不完整）');
    });
    expect(screen.getByRole('alert')).not.toHaveTextContent('该版本已删除或不可用');
  });
});

describe('fixed report 404 fallback', () => {
  it('a 404 on another id clears the previously loaded fixed body', async () => {
    // 预置现存正文：固定入口 A 已加载，历史里的 B 已被删除（404）——
    // 旧 A 的 Markdown/下载入口不得残留（提示与「已回到模块默认视图」一致）
    getMock.mockImplementation((url: string) => {
      if (url === HISTORY_URL) {
        return Promise.resolve({ data: { success: true, data: [{ id: ID_B, stock_code: '600519', stock_name: '贵州茅台', created_at: '2026-11-05T12:00:00' }], total: 1 } });
      }
      if (url.endsWith(ID_A)) return Promise.resolve(detailOf(ID_A, 'A 正文'));
      return Promise.reject(axiosError(404));
    });
    renderAt(`/sector-analysis?report=${ID_A}`);
    await waitFor(() => expect(screen.getByTestId('report-markdown')).toHaveTextContent('A 正文'));
    fireEvent.click(screen.getByRole('button', { name: /历史报告/ }));
    const historyButtons = await screen.findAllByText('贵州茅台');
    fireEvent.click(historyButtons[0]); // 选已删除的 B
    await waitFor(() => {
      expect(screen.getByRole('alert')).toHaveTextContent('该版本已删除或不可用，已回到板块分析模块');
    });
    expect(screen.queryByTestId('report-markdown')).toBeNull(); // 旧 A 正文已清
    expect(screen.queryByText('A 正文')).not.toBeInTheDocument();
  });
});

describe('browser back from a rendered fixed version', () => {
  it('clears the already-rendered body when returning to the bare module', async () => {
    // 已渲染固定 A（GET 完成、正文在页），Back 到无 report 的裸模块——
    // 旧 A 正文与其下载入口不得残留
    renderAt(`/sector-analysis?report=${ID_A}`);
    await waitFor(() => expect(screen.getByTestId('report-markdown')).toHaveTextContent('A 正文'));
    fireEvent.click(screen.getByText('nav-clear')); // 浏览器 Back：URL 回裸模块
    await waitFor(() => {
      expect(screen.queryByTestId('report-markdown')).toBeNull();
    });
    expect(screen.queryByText('A 正文')).not.toBeInTheDocument();
  });

  it('an internally-triggered param clear keeps the freshly loaded report', async () => {
    // 内部清参（历史选择 B）同步基准后清 URL——刚选择的 B 不被误清
    renderAt(`/sector-analysis?report=${ID_A}`);
    await waitFor(() => expect(screen.getByTestId('report-markdown')).toHaveTextContent('A 正文'));
    fireEvent.click(screen.getByRole('button', { name: /历史报告/ }));
    const historyButtons = await screen.findAllByText('贵州茅台');
    fireEvent.click(historyButtons[0]); // 历史选择 B（内部清参）
    await waitFor(() => expect(screen.getByTestId('report-markdown')).toHaveTextContent('B 正文'));
  });
});

describe('cross-module navigation invalidates unmounted intents', () => {
  const FD_ID = 'fd_200001010000_999';

  function LocationProbe() {
    const location = useLocation();
    return <span data-testid="location-probe">{location.pathname + location.search}</span>;
  }

  // 真实双页面 + 真实 Link 导航（侧栏跳转的等价形态）：路由切换卸载旧页面，
  // 迟到的旧请求不得用旧 pathname 把用户拉回旧模块（issue #126 复审）。
  function CrossModuleApp() {
    return (
      <>
        <nav>
          <Link to="/financial-analysis">个股财务分析</Link>
        </nav>
        <Routes>
          <Route path="/fundamentals" element={<FundamentalsPage />} />
          <Route path="/financial-analysis" element={<FinancialAnalysisPage />} />
        </Routes>
        <LocationProbe />
      </>
    );
  }

  function renderCrossModule(initialUrl: string) {
    return render(
      <MemoryRouter initialEntries={[initialUrl]}>
        <CrossModuleApp />
      </MemoryRouter>,
    );
  }

  const moduleHistory = (url: string) =>
    url === '/api/v1/fundamentals/reports' || url === '/api/v1/financial-analysis/reports'
      ? Promise.resolve({ data: { success: true, data: [], total: 0 } })
      : Promise.reject(axiosError(404));

  it('a slow 404 from an unmounted module cannot navigate the user back', async () => {
    let rejectFd!: (e: unknown) => void;
    getMock.mockImplementation((url: string) => {
      if (url.endsWith(`reports/${FD_ID}`)) return new Promise((_done, bad) => { rejectFd = bad; });
      return moduleHistory(url);
    });
    renderCrossModule(`/fundamentals?report=${FD_ID}`); // 固定入口 GET 悬挂
    fireEvent.click(screen.getByRole('link', { name: '个股财务分析' }));
    await waitFor(() => expect(screen.getByTestId('location-probe')).toHaveTextContent('/financial-analysis'));
    rejectFd(axiosError(404)); // 放行真实 404：旧组件已卸载
    // 迟到 404 分支的 setSearchParams 用捕获的旧 pathname 导航——卸载作废
    // 意图后不得发生（用户留在财务分析模块）
    await act(async () => { await new Promise((done) => setTimeout(done, 0)); }); // flush 迟到回调与导航提交
    expect(screen.getByTestId('location-probe')).toHaveTextContent('/financial-analysis');
  });

  it('a late generate success from an unmounted module cannot clear the URL back', async () => {
    let resolvePost!: (value: unknown) => void;
    postMock.mockReturnValue(new Promise((done) => { resolvePost = done; }));
    getMock.mockImplementation((url: string) => {
      if (url.endsWith(`reports/${FD_ID}`)) return Promise.resolve(detailOf(FD_ID, '旧固定正文'));
      return moduleHistory(url);
    });
    renderCrossModule(`/fundamentals?report=${FD_ID}`); // URL 指向旧固定版本
    await waitFor(() => expect(screen.getByTestId('report-markdown')).toHaveTextContent('旧固定正文'));
    fireEvent.click(screen.getByText('mock-select-stock'));
    fireEvent.click(screen.getByRole('button', { name: '生成报告' })); // POST 悬挂
    await waitFor(() => expect(postMock).toHaveBeenCalled());
    fireEvent.click(screen.getByRole('link', { name: '个股财务分析' }));
    await waitFor(() => expect(screen.getByTestId('location-probe')).toHaveTextContent('/financial-analysis'));
    resolvePost({ data: { report_id: 'fd_200001010001_1', markdown: '新正文', status: 'success' } });
    // 迟到成功分支的 clearFixedReport 同一意图守卫：卸载后不导航回 /fundamentals
    await act(async () => { await new Promise((done) => setTimeout(done, 0)); }); // flush 迟到回调与导航提交
    expect(screen.getByTestId('location-probe')).toHaveTextContent('/financial-analysis');
  });

  it('a 404 landing inside the lazy-load window cannot navigate the user back', async () => {
    // 懒加载窗口：history 提交（浏览器地址已换模块）但旧页面未卸载——此窗口
    // 内 seq 仍是最新、卸载清理未跑，只有意图开始时的浏览器路由快照能挡住
    // 迟到 404 的旧 pathname 导航（真实 Chromium 复现路径）
    let rejectFd!: (e: unknown) => void;
    getMock.mockImplementation((url: string) => {
      if (url.endsWith(`reports/${FD_ID}`)) return new Promise((_done, bad) => { rejectFd = bad; });
      return moduleHistory(url);
    });
    renderCrossModule(`/fundamentals?report=${FD_ID}`);
    window.history.pushState({}, '', '/financial-analysis'); // history 已提交、组件未卸载
    try {
      rejectFd(axiosError(404)); // 真实 404 在窗口内返回
      await act(async () => { await new Promise((done) => setTimeout(done, 0)); }); // flush 迟到回调与导航提交
      // 不得发生：旧组件用旧 pathname 的清参导航（路由回退到裸 /fundamentals）
      expect(window.location.pathname).toBe('/financial-analysis');
      expect(screen.getByTestId('location-probe')).toHaveTextContent('/fundamentals?report=' + FD_ID);
    } finally {
      window.history.replaceState({}, '', '/');
    }
  });

  it('a late generate success inside the lazy-load window cannot clear the URL back', async () => {
    let resolvePost!: (value: unknown) => void;
    postMock.mockReturnValue(new Promise((done) => { resolvePost = done; }));
    getMock.mockImplementation((url: string) => {
      if (url.endsWith(`reports/${FD_ID}`)) return Promise.resolve(detailOf(FD_ID, '旧固定正文'));
      return moduleHistory(url);
    });
    renderCrossModule(`/fundamentals?report=${FD_ID}`);
    await waitFor(() => expect(screen.getByTestId('report-markdown')).toHaveTextContent('旧固定正文'));
    fireEvent.click(screen.getByText('mock-select-stock'));
    fireEvent.click(screen.getByRole('button', { name: '生成报告' })); // POST 悬挂
    await waitFor(() => expect(postMock).toHaveBeenCalled());
    window.history.pushState({}, '', '/financial-analysis'); // 用户已在别的模块
    try {
      resolvePost({ data: { report_id: 'fd_200001010001_1', markdown: '新正文', status: 'success' } });
      await act(async () => { await new Promise((done) => setTimeout(done, 0)); }); // flush 迟到回调与导航提交
      // 迟到成功的 clearFixedReport 用旧组件捕获的 searchParams 清参导航——
      // 窗口内路由快照不匹配即作废，用户不被拉回
      expect(window.location.pathname).toBe('/financial-analysis');
      expect(screen.getByTestId('location-probe')).toHaveTextContent('/fundamentals?report=' + FD_ID);
    } finally {
      window.history.replaceState({}, '', '/');
    }
  });
});
