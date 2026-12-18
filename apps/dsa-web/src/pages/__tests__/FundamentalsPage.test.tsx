import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { MemoryRouter } from 'react-router-dom';
import FundamentalsPage from '../FundamentalsPage';
import { AxiosError } from 'axios';

const { get, post } = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));
vi.mock('../../api/index', () => ({ default: { get, post } }));
vi.mock('../../components/StockAutocomplete/StockAutocomplete', () => ({
  StockAutocomplete: ({ onSubmit }: { onSubmit: (code: string, name: string) => void }) =>
    <button onClick={() => onSubmit('600519', '样本')}>选择样本</button>,
}));
vi.mock('../../components/report/ReportMarkdownBody', () => ({
  ReportMarkdownBody: ({ content }: { content: string }) => <div>{content}</div>,
}));

beforeEach(() => {
  vi.clearAllMocks();
  get.mockResolvedValue({ data: { data: [] } });
});

const renderPage = (initialEntries?: string[]) =>
  render(
    <MemoryRouter initialEntries={initialEntries}>
      <FundamentalsPage />
    </MemoryRouter>,
  );

describe('Fundamentals refresh intent', () => {
  it('blocks duplicate in-flight refresh and treats a later click as a new intent', async () => {
    let resolve!: (value: unknown) => void;
    post.mockReturnValue(new Promise((done) => { resolve = done; }));
    renderPage();
    fireEvent.click(screen.getByText('选择样本'));
    const refresh = screen.getByRole('button', { name: '刷新数据并生成新报告' });
    act(() => { fireEvent.click(refresh); fireEvent.click(refresh); });
    expect(post).toHaveBeenCalledTimes(1);
    expect(post.mock.calls[0][2]).toEqual({ timeout: 330000 });
    expect(post.mock.calls[0][0]).toContain('force_refresh=true');
    expect(screen.getByText('刷新财务数据中...')).toBeInTheDocument();
    await act(async () => { resolve({ data: { report_id: 'fd_202610091200_1', markdown: 'partial 财务品质' } }); });
    expect(screen.getByText(/新报告已保存/)).toBeInTheDocument();
    post.mockResolvedValue({ data: { report_id: 'fd_202610091200_2', markdown: 'partial 新版本' } });
    fireEvent.click(screen.getByRole('button', { name: '刷新数据并生成新报告' }));
    await waitFor(() => expect(post).toHaveBeenCalledTimes(2));
  });

  it('keeps the displayed old report on POST failure and does not retry', async () => {
    post.mockResolvedValueOnce({ data: { report_id: 'fd_202610091200', markdown: '已有报告' } });
    renderPage();
    fireEvent.click(screen.getByText('选择样本'));
    fireEvent.click(screen.getByRole('button', { name: '生成报告' }));
    await screen.findByText('已有报告');
    expect(post.mock.calls[0][0]).toContain('force_refresh=false');
    post.mockRejectedValueOnce(new Error('受控错误'));
    fireEvent.click(screen.getByRole('button', { name: '刷新数据并生成新报告' }));
    await screen.findByText(/操作不会自动重试/);
    expect(screen.getByText('已有报告')).toBeInTheDocument();
    expect(post).toHaveBeenCalledTimes(2);
  });
  it('shows saved partial results without claiming the report is complete', async () => {
    post.mockResolvedValue({ data: { report_id: 'fd_202610121800_1', status: 'partial', markdown: '业务画像未完成；财务数据已保留' } });
    renderPage();
    fireEvent.click(screen.getByText('选择样本'));
    fireEvent.click(screen.getByRole('button', { name: '生成报告' }));
    await screen.findByText(/已保存部分报告/);
    expect(screen.getByText('业务画像未完成；财务数据已保留')).toBeInTheDocument();
    expect(post).toHaveBeenCalledTimes(1);
  });

  it('refreshes history once after client timeout without retrying or adopting an unrelated report', async () => {
    get.mockResolvedValueOnce({ data: { data: [] } });
    post.mockRejectedValueOnce(new AxiosError('timeout of 330000ms exceeded', 'ECONNABORTED'));
    renderPage();
    fireEvent.click(screen.getByText('选择样本'));
    await waitFor(() => expect(get).toHaveBeenCalledTimes(1));
    get.mockResolvedValueOnce({ data: { data: [{ id: 'fd_202610211200', stock_code: '600519', stock_name: '另一次请求的报告' }] } });
    fireEvent.click(screen.getByRole('button', { name: '生成报告' }));
    await screen.findByText(/本次等待已结束/);
    expect(screen.getByText('另一次请求的报告')).toBeInTheDocument();
    expect(screen.getByText('输入股票，生成经营模式/主营产品/行业地位/龙头对比的详细基本面报告')).toBeInTheDocument();
    expect(get).toHaveBeenCalledTimes(2);
    expect(post).toHaveBeenCalledTimes(1);
  });

  it('does not report generation failure when only history refresh fails', async () => {
    renderPage();
    await waitFor(() => expect(get).toHaveBeenCalledTimes(1));
    get.mockRejectedValueOnce(new Error('历史列表暂不可用'));
    post.mockResolvedValueOnce({ data: { report_id: 'fd_202610211200', status: 'partial', markdown: '已经保存的部分报告' } });
    fireEvent.click(screen.getByText('选择样本'));
    fireEvent.click(screen.getByRole('button', { name: '生成报告' }));
    await screen.findByText('已经保存的部分报告');
    expect(screen.getByText(/已保存部分报告/)).toBeInTheDocument();
    expect(screen.getByText(/历史列表刷新失败/)).toBeInTheDocument();
    expect(screen.queryByText(/操作不会自动重试/)).not.toBeInTheDocument();
  });

  it('keeps a server timeout distinct when the recovery history request also fails', async () => {
    renderPage();
    await waitFor(() => expect(get).toHaveBeenCalledTimes(1));
    get.mockRejectedValueOnce(new Error('history unavailable'));
    post.mockRejectedValueOnce(Object.assign(new AxiosError('服务端模型请求超时', 'ECONNABORTED'), { response: { status: 504 } }));
    fireEvent.click(screen.getByText('选择样本'));
    fireEvent.click(screen.getByRole('button', { name: '生成报告' }));
    await screen.findByText(/服务端模型请求超时/);
    await screen.findByText(/历史列表刷新失败/);
    expect(screen.queryByText(/本次等待已结束/)).not.toBeInTheDocument();
    expect(get).toHaveBeenCalledTimes(2);
    expect(post).toHaveBeenCalledTimes(1);
  });

});

describe('Fixed-version entry from linked deep research reports (issue #124)', () => {
  it('opens the requested report from the ?report= URL parameter', async () => {
    get.mockResolvedValueOnce({ data: { data: [] } }); // 历史列表
    get.mockResolvedValueOnce({ data: { data: { markdown: '关联的基本面正文', stock_name: '样本' } } });
    renderPage(['/fundamentals?report=fd_202612090900']);
    await screen.findByText('关联的基本面正文');
    expect(get).toHaveBeenCalledTimes(2);
    expect(get.mock.calls[1][0]).toBe('/api/v1/fundamentals/reports/fd_202612090900');
  });

  it('shows the deleted-version notice and returns to the module default on 404', async () => {
    get.mockResolvedValueOnce({ data: { data: [] } }); // 历史列表
    const notFound = Object.assign(new AxiosError('Request failed with status code 404'), { response: { status: 404 } });
    get.mockRejectedValueOnce(notFound);
    renderPage(['/fundamentals?report=fd_202612090900']);
    await screen.findByText(/该版本已删除或不可用/);
    // 回到模块默认视图：生成入口可见，未渲染任何报告正文
    expect(screen.getByText('输入股票，生成经营模式/主营产品/行业地位/龙头对比的详细基本面报告')).toBeInTheDocument();
    expect(screen.queryByText('关联的基本面正文')).not.toBeInTheDocument();
    expect(get).toHaveBeenCalledTimes(2);
  });

  it('ignores URL report parameters that do not match the report-id whitelist', async () => {
    renderPage(['/fundamentals?report=../etc/passwd']);
    await waitFor(() => expect(get).toHaveBeenCalledTimes(1)); // 仅历史列表
    expect(screen.queryByText(/该版本已删除或不可用/)).not.toBeInTheDocument();
  });

  it('does not jump back to the linked version after selecting another report', async () => {
    get.mockResolvedValueOnce({ data: { data: [
      { id: 'fd_202612090900', stock_code: '600519', stock_name: '样本' },
      { id: 'fd_202612090901', stock_code: '600519', stock_name: '另一次请求的报告' },
    ] } });
    get.mockResolvedValueOnce({ data: { data: { markdown: '关联版本正文' } } });
    renderPage(['/fundamentals?report=fd_202612090900']);
    await screen.findByText('关联版本正文');
    get.mockResolvedValueOnce({ data: { data: { markdown: '历史另一份正文' } } });
    fireEvent.click(screen.getByText('另一次请求的报告'));
    await screen.findByText('历史另一份正文');
    // detail 更新后不自动跳回 URL 里的固定版
    await waitFor(() => expect(screen.queryByText('关联版本正文')).not.toBeInTheDocument());
    expect(get).toHaveBeenCalledTimes(3);
  });

  it('a slow 404 select cannot wipe a freshly generated result', async () => {
    // 选择意图序号：生成开始即接管当前内容，迟到的 404 只能被丢弃。
    get.mockResolvedValueOnce({ data: { data: [
      { id: 'fd_202612090900', stock_code: '600519', stock_name: '旧样本' },
    ] } });
    let rejectSlow!: (e: unknown) => void;
    get.mockImplementationOnce(() => new Promise((_, reject) => { rejectSlow = reject; }));
    renderPage();
    await waitFor(() => expect(get).toHaveBeenCalledTimes(1));
    fireEvent.click(screen.getByText('旧样本')); // 慢 GET 进行中
    fireEvent.click(screen.getByText('选择样本'));
    post.mockResolvedValueOnce({ data: { report_id: 'fd_202612090901', status: 'success', markdown: '新生成正文' } });
    fireEvent.click(screen.getByRole('button', { name: '生成报告' })); // 更新的选择意图
    await screen.findByText('新生成正文');
    const notFound = Object.assign(new AxiosError('Request failed with status code 404'), { response: { status: 404 } });
    await act(async () => { rejectSlow(notFound); }); // 迟到的 404
    expect(screen.getByText('新生成正文')).toBeInTheDocument(); // 新结果不被清掉
    expect(screen.queryByText(/该版本已删除或不可用/)).not.toBeInTheDocument();
  });

  it('a slow generation result cannot overwrite a newer URL-selected version', async () => {
    get.mockResolvedValueOnce({ data: { data: [
      { id: 'fd_202612090901', stock_code: '600519', stock_name: '历史样本' },
    ] } });
    get.mockResolvedValueOnce({ data: { data: { markdown: '关联版本正文' } } });
    let resolvePost!: (v: unknown) => void;
    post.mockReturnValueOnce(new Promise((done) => { resolvePost = done; }));
    renderPage(['/fundamentals?report=fd_202612090900']);
    await screen.findByText('关联版本正文');
    fireEvent.click(screen.getByRole('button', { name: '生成报告' })); // 慢 POST 进行中
    get.mockResolvedValueOnce({ data: { data: { markdown: '历史另一份正文' } } });
    get.mockResolvedValueOnce({ data: { data: [] } }); // 生成 finally 里的历史刷新
    fireEvent.click(screen.getByText('历史样本')); // URL/历史选择意图接管
    await screen.findByText('历史另一份正文');
    await act(async () => { resolvePost({ data: { report_id: 'fd_202612090902', status: 'success', markdown: '慢生成新报告' } }); });
    expect(screen.getByText('历史另一份正文')).toBeInTheDocument(); // 慢 POST 结果被丢弃
    expect(screen.queryByText('慢生成新报告')).not.toBeInTheDocument();
    expect(screen.queryByText(/新报告已保存/)).not.toBeInTheDocument();
  });

});
