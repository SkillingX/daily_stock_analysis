// 固定版本入口的路由行为（issue #125 复审）：真 MemoryRouter 串连 URL 变化、
// 清参/浏览器返回、历史选择与迟到响应的意图收敛。供应商/后端边界用 apiClient
// mock；页面交互走真实组件逻辑与真实路由历史。
import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import { MemoryRouter, useSearchParams } from 'react-router-dom';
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

const HISTORY_URL = '/api/v1/sector-analysis/reports';
const ID_A = 'sa_202611010900';
const ID_B = 'sa_202611051200';

function axiosError(status: number): Error & { response?: unknown; isAxiosError?: boolean } {
  const err = new Error(`Request failed with status code ${status}`) as Error & { response?: unknown; isAxiosError?: boolean };
  err.response = { status, data: {} };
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
      if (url.endsWith(ID_A)) return Promise.reject(axiosError(500));
      return Promise.reject(axiosError(404));
    });
    renderAt(`/sector-analysis?report=${ID_A}`);
    // 服务故障：提示读取失败（不冒充版本已删除），URL 保留供重试
    await waitFor(() => {
      expect(screen.getByRole('alert')).toHaveTextContent('报告读取失败');
    });
  });

  it('a stale generation failure cannot override a newer selection', async () => {
    let rejectPost!: (value: unknown) => void;
    postMock.mockReturnValue(new Promise((_done, reject) => { rejectPost = reject; }));
    getMock.mockImplementation((url: string) => {
      if (url === HISTORY_URL) return Promise.resolve({ data: { success: true, data: [], total: 0 } });
      return Promise.reject(axiosError(404));
    });
    renderAt('/sector-analysis');
    fireEvent.click(screen.getByText('mock-select-stock'));
    fireEvent.click(screen.getByRole('button', { name: /生成报告/ }));
    // 生成在途时用户切换选择意图（新意图使旧生成回调过期）
    fireEvent.click(screen.getByText('nav-clear'));
    rejectPost(new Error('boom'));
    await waitFor(() => {
      const alertText = screen.queryByRole('alert')?.textContent ?? '';
      expect(alertText).not.toContain('生成失败');
    });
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
