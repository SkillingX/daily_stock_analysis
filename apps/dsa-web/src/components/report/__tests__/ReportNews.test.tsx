import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { historyApi } from '../../../api/history';
import { ReportNews } from '../ReportNews';

vi.mock('../../../api/history', () => ({
  historyApi: {
    getNews: vi.fn(),
  },
}));

type NewsResponse = Awaited<ReturnType<typeof historyApi.getNews>>;

interface Deferred<T> {
  promise: Promise<T>;
  resolve: (value: T) => void;
  reject: (reason?: unknown) => void;
}

function deferred<T>(): Deferred<T> {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

describe('ReportNews', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('renders news items and refreshes with preserved subpanel styling', async () => {
    vi.mocked(historyApi.getNews).mockResolvedValue({
      total: 1,
      items: [
        {
          title: '茅台发布最新经营数据',
          snippet: '公司披露季度经营情况，市场关注度提升。',
          url: 'https://example.com/news',
        },
      ],
    });

    const { container } = render(<ReportNews recordId={1} />);

    expect(await screen.findByText('茅台发布最新经营数据')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: '跳转' })).toHaveAttribute('href', 'https://example.com/news');
    expect(screen.getByText('相关资讯')).toBeVisible();
    expect(screen.getByText('是否用于分析以输入数据块为准。')).toBeVisible();
    expect(container.querySelector('.home-panel-card')).toBeTruthy();
    expect(container.querySelector('.home-subpanel')).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: '刷新' }));

    await waitFor(() => {
      expect(historyApi.getNews).toHaveBeenCalledTimes(2);
    });
  });

  it('marks legacy unknown attribution visibly', async () => {
    vi.mocked(historyApi.getNews).mockResolvedValue({
      total: 1,
      evidenceStatus: 'unknown',
      items: [
        {
          title: '旧记录资讯',
          snippet: '归属无法证明。',
          url: 'https://example.com/legacy',
        },
      ],
    });

    render(<ReportNews recordId={1} />);

    expect(await screen.findByText('旧记录资讯')).toBeInTheDocument();
    expect(screen.getByText('归属未知')).toBeVisible();
    expect(screen.queryByText('本次采用')).not.toBeInTheDocument();
    expect(screen.queryByText('相关资讯')).toBeVisible();
  });

  it('renders the empty state when no news exists', async () => {
    vi.mocked(historyApi.getNews).mockResolvedValue({
      total: 0,
      items: [],
    });

    render(<ReportNews recordId={1} />);

    expect(await screen.findByText('暂无相关资讯')).toBeInTheDocument();
    expect(screen.getByText('可稍后刷新以获取最新资讯。')).toBeInTheDocument();
  });

  it('localizes the empty state description for english reports', async () => {
    vi.mocked(historyApi.getNews).mockResolvedValue({
      total: 0,
      items: [],
    });

    render(<ReportNews recordId={1} language="en" />);

    expect(await screen.findByText('No related news')).toBeInTheDocument();
    expect(screen.getByText('Refresh later to check for the latest updates.')).toBeInTheDocument();
    expect(screen.getByText('Related News')).toBeVisible();
    expect(screen.getByText('Analysis input is shown in Input Blocks.')).toBeVisible();
  });

  it('renders the error state and supports retry', async () => {
    vi.mocked(historyApi.getNews)
      .mockRejectedValueOnce(new Error('network failed'))
      .mockResolvedValueOnce({
        total: 1,
        items: [
          {
            title: '重试成功',
            snippet: '第二次请求成功返回。',
            url: 'https://example.com/retry',
          },
        ],
      });

    render(<ReportNews recordId={1} />);

    expect(await screen.findByRole('alert')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: '重试' }));

    expect(await screen.findByText('重试成功')).toBeInTheDocument();
  });

  it('ignores a late success from report A after switching to report B', async () => {
    const requestA = deferred<NewsResponse>();
    const requestB = deferred<NewsResponse>();
    vi.mocked(historyApi.getNews)
      .mockImplementationOnce(() => requestA.promise)
      .mockImplementationOnce(() => requestB.promise);

    const { rerender } = render(<ReportNews recordId={1} />);
    rerender(<ReportNews recordId={2} />);

    // A 的响应在切换后才返回：不得覆盖 B 的状态
    await act(async () => {
      requestA.resolve({
        total: 1,
        items: [{ title: 'A 的旧资讯', snippet: 'A', url: 'https://a.example.com' }],
      });
    });

    expect(screen.queryByText('A 的旧资讯')).not.toBeInTheDocument();
    expect(screen.getByText('加载资讯中...')).toBeInTheDocument();

    requestB.resolve({
      total: 1,
      items: [{ title: 'B 的资讯', snippet: 'B', url: 'https://b.example.com' }],
    });

    expect(await screen.findByText('B 的资讯')).toBeInTheDocument();
    expect(screen.queryByText('A 的旧资讯')).not.toBeInTheDocument();
  });

  it('ignores a late error from report A after switching to report B', async () => {
    const requestA = deferred<NewsResponse>();
    const requestB = deferred<NewsResponse>();
    vi.mocked(historyApi.getNews)
      .mockImplementationOnce(() => requestA.promise)
      .mockImplementationOnce(() => requestB.promise);

    const { rerender } = render(<ReportNews recordId={1} />);
    rerender(<ReportNews recordId={2} />);

    // A 的请求在切换后才失败：B 不得显示 A 的错误
    await act(async () => {
      requestA.reject(new Error('A failed late'));
    });

    expect(screen.queryByRole('alert')).not.toBeInTheDocument();

    requestB.resolve({ total: 0, items: [] });
    expect(await screen.findByText('暂无相关资讯')).toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('does not let a stale request finish the loading of the newer request', async () => {
    const requestA = deferred<NewsResponse>();
    const requestB = deferred<NewsResponse>();
    vi.mocked(historyApi.getNews)
      .mockImplementationOnce(() => requestA.promise)
      .mockImplementationOnce(() => requestB.promise);

    const { rerender } = render(<ReportNews recordId={1} />);
    rerender(<ReportNews recordId={2} />);

    // A 晚到结束（成功）也不得结束 B 的 loading
    await act(async () => {
      requestA.resolve({ total: 0, items: [] });
    });
    expect(screen.getByText('加载资讯中...')).toBeInTheDocument();

    requestB.resolve({ total: 0, items: [] });
    await waitFor(() => {
      expect(screen.getByText('暂无相关资讯')).toBeInTheDocument();
    });
    expect(screen.queryByText('加载资讯中...')).not.toBeInTheDocument();
  });

  it('keeps the newest response when two refreshes settle out of order', async () => {
    const requestFirst = deferred<NewsResponse>();
    const requestSecond = deferred<NewsResponse>();
    vi.mocked(historyApi.getNews)
      .mockImplementationOnce(() => requestFirst.promise)
      .mockImplementationOnce(() => requestSecond.promise);

    render(<ReportNews recordId={1} />);

    fireEvent.click(screen.getByRole('button', { name: '刷新' }));

    // 第二次刷新先返回，第一次的旧响应后返回：以最新响应为准
    requestSecond.resolve({
      total: 1,
      items: [{ title: '最新响应', snippet: '新', url: 'https://new.example.com' }],
    });
    expect(await screen.findByText('最新响应')).toBeInTheDocument();

    await act(async () => {
      requestFirst.resolve({
        total: 1,
        items: [{ title: '过期响应', snippet: '旧', url: 'https://old.example.com' }],
      });
    });

    expect(screen.getByText('最新响应')).toBeInTheDocument();
    expect(screen.queryByText('过期响应')).not.toBeInTheDocument();
  });

  it('clears stale content synchronously when switching records', async () => {
    vi.mocked(historyApi.getNews).mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          resolve({
            total: 1,
            items: [
              {
                title: 'A 的已显示资讯',
                snippet: 'A',
                url: 'https://a.example.com',
              },
            ],
          });
        }),
    );
    vi.mocked(historyApi.getNews).mockImplementationOnce(
      () => new Promise(() => undefined),
    );

    const { rerender } = render(<ReportNews recordId={1} />);
    expect(await screen.findByText('A 的已显示资讯')).toBeInTheDocument();

    // 切换后立即（渲染期）清空旧内容，不闪旧报告的资讯
    rerender(<ReportNews recordId={2} />);
    expect(screen.queryByText('A 的已显示资讯')).not.toBeInTheDocument();
    expect(screen.getByText('加载资讯中...')).toBeInTheDocument();
  });

  it('groups frozen adopted and supplemental evidence separately', async () => {
    vi.mocked(historyApi.getNews).mockResolvedValueOnce({
      total: 2,
      evidenceStatus: 'frozen',
      items: [
        {
          title: '报告采用版本',
          snippet: '保存时的版本',
          url: 'https://example.com/v1',
          evidenceClass: 'adopted',
        },
        {
          title: '后补版本',
          snippet: '运行后更新的版本',
          url: 'https://example.com/v1',
          evidenceClass: 'supplement',
        },
      ],
      adoptedItems: [
        {
          title: '报告采用版本',
          snippet: '保存时的版本',
          url: 'https://example.com/v1',
          evidenceClass: 'adopted',
        },
      ],
      supplementItems: [
        {
          title: '后补版本',
          snippet: '运行后更新的版本',
          url: 'https://example.com/v1',
          evidenceClass: 'supplement',
        },
      ],
    });

    render(<ReportNews recordId={1} />);

    expect(await screen.findByText('报告采用版本')).toBeInTheDocument();
    expect(screen.getByText('后补版本')).toBeInTheDocument();
    expect(screen.getByText('本次采用')).toBeVisible();
    expect(screen.getByText('后补')).toBeInTheDocument();
    expect(screen.queryByText('归属未知')).not.toBeInTheDocument();
  });

  it('renders full grouped view from group fields when items are capped', async () => {
    // 旧契约：items 总数受 limit 约束（只剩 1 条 adopted）；
    // 分组字段携带完整分类内容，Web 按组渲染全部
    vi.mocked(historyApi.getNews).mockResolvedValueOnce({
      total: 1,
      evidenceStatus: 'frozen',
      items: [
        {
          title: '报告采用版本',
          snippet: '保存时的版本',
          url: 'https://example.com/v1',
          evidenceClass: 'adopted',
        },
      ],
      adoptedItems: [
        {
          title: '报告采用版本',
          snippet: '保存时的版本',
          url: 'https://example.com/v1',
          evidenceClass: 'adopted',
        },
      ],
      supplementItems: [
        {
          title: '被 limit 挤出的后补',
          snippet: '仍在分组字段里可见',
          url: 'https://example.com/v2',
          evidenceClass: 'supplement',
        },
      ],
    });

    render(<ReportNews recordId={1} />);

    expect(await screen.findByText('报告采用版本')).toBeInTheDocument();
    expect(screen.getByText('被 limit 挤出的后补')).toBeInTheDocument();
    expect(screen.getByText('后补')).toBeInTheDocument();
  });
});
