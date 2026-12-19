import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import StockScreeningPage from '../StockScreeningPage';

const {
  enableAlphaSift,
  getAlphaSiftStatus,
  getHotspotDetail,
  getHotspots,
  getStrategies,
  getScreenTask,
  navigate,
  promoteCandidates,
  resetLastScreenResult,
  screenStocks,
  startScreenTask,
} = vi.hoisted(() => {
  let lastScreenResult: unknown = null;
  const screenStocks = vi.fn();
  const startScreenTask = vi.fn(async (payload: unknown) => {
    lastScreenResult = await screenStocks(payload);
    return {
      taskId: 'screen-task-1',
      traceId: 'screen-task-1',
      status: 'pending',
      message: 'AlphaSift 选股任务已提交',
      strategy: 'dual_low',
      market: 'cn',
      maxResults: 3,
    };
  });
  const getScreenTask = vi.fn(async (taskId: string) => {
    void taskId;
    return {
      taskId: 'screen-task-1',
      traceId: 'screen-task-1',
      status: 'completed',
      progress: 100,
      message: '任务执行完成',
      result: lastScreenResult,
    };
  });
  return {
    enableAlphaSift: vi.fn(),
    getAlphaSiftStatus: vi.fn(),
    getHotspotDetail: vi.fn(),
    getHotspots: vi.fn(),
    getStrategies: vi.fn(),
    getScreenTask,
    navigate: vi.fn(),
    promoteCandidates: vi.fn(),
    resetLastScreenResult: () => {
      lastScreenResult = null;
    },
    screenStocks,
    startScreenTask,
  };
});

vi.mock('react-router-dom', async () => {
  const actual = await vi.importActual<typeof import('react-router-dom')>('react-router-dom');
  return {
    ...actual,
    useNavigate: () => navigate,
  };
});

vi.mock('../../api/alphasift', () => ({
  alphasiftApi: {
    enable: () => enableAlphaSift(),
    getStatus: () => getAlphaSiftStatus(),
    getHotspotDetail: (payload: unknown) => getHotspotDetail(payload),
    getHotspots: (payload: unknown) => getHotspots(payload),
    getStrategies: (payload?: { engine?: string }) => getStrategies(payload),
    getScreenTask: (taskId: string) => getScreenTask(taskId),
    promoteCandidates: (payload: unknown) => promoteCandidates(payload),
    screen: (payload: unknown) => screenStocks(payload),
    startScreen: (payload: unknown) => startScreenTask(payload),
  },
}));

const mockStrategiesResponse = {
  enabled: true,
  strategies: [
    {
      id: 'dual_low',
      name: 'Dual Low',
      title: 'Dual Low',
      description: 'Low valuation strategy',
      category: 'value',
      tag: 'value',
      tags: ['value'],
      marketScope: ['cn'],
    },
  ],
  strategyCount: 1,
};

function createDeferred<T>() {
  let resolve: (value: T) => void = () => {};
  let reject: (reason?: unknown) => void = () => {};
  const promise = new Promise<T>((resolvePromise, rejectPromise) => {
    resolve = resolvePromise;
    reject = rejectPromise;
  });
  return { promise, resolve, reject };
}

describe('StockScreeningPage', () => {
  beforeEach(() => {
    enableAlphaSift.mockReset();
    getAlphaSiftStatus.mockReset();
    getHotspotDetail.mockReset();
    getHotspots.mockReset();
    getStrategies.mockReset();
    getScreenTask.mockClear();
    navigate.mockReset();
    promoteCandidates.mockReset();
    resetLastScreenResult();
    screenStocks.mockReset();
    startScreenTask.mockClear();
    getStrategies.mockResolvedValue(mockStrategiesResponse);
    getHotspotDetail.mockResolvedValue({
      enabled: true,
      provider: 'akshare',
      topic: 'AI算力',
      name: 'AI算力',
      canonicalTopic: '算力',
      summary: 'AI算力 盘中发酵。',
      qualityStatus: 'stale',
      missingFields: ['live_stocks'],
      fallbackUsed: true,
      stale: true,
      staleAgeHours: 2.5,
      sourceErrors: ['akshare timeout'],
      route: [{ title: '盘中发酵', description: '出现大笔买入。', source: 'eastmoney_board_change' }],
      stocks: [{
        code: '300000',
        name: '中际旭创',
        role: '核心龙头',
        hotStockScore: 88,
        source: 'last_good_cache.leader_stocks',
        sourceConfidence: 0.65,
        fallbackUsed: true,
      }],
      stockCount: 1,
    });
    getHotspots.mockResolvedValue({ enabled: true, provider: 'akshare', hotspots: [], hotspotCount: 0 });
    window.sessionStorage.clear();
  });

  it('re-syncs enabled state when AlphaSift availability check fails after config is enabled', async () => {
    getAlphaSiftStatus
      .mockResolvedValueOnce({
        enabled: false,
        available: false,
        installSpecIsDefault: true,
      })
      .mockResolvedValueOnce({
        enabled: true,
        available: false,
        installSpecIsDefault: true,
      });
    enableAlphaSift.mockRejectedValueOnce(new Error('AlphaSift 适配层不可用。请执行 pip install -r requirements.txt'));

    render(<StockScreeningPage />);

    expect(await screen.findByText('选股未开启')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /运行选股/ })).toBeDisabled();

    fireEvent.click(screen.getByRole('button', { name: '开启 AlphaSift' }));

    await waitFor(() => expect(getAlphaSiftStatus).toHaveBeenCalledTimes(2));
    expect(screen.getByText('选股未开启')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /运行选股/ })).toBeDisabled();
    expect(screen.getByText(/适配层当前不可用/)).toBeInTheDocument();
    expect(screen.getByText('AlphaSift 适配层不可用。请执行 pip install -r requirements.txt')).toBeInTheDocument();
  });

  it('loads AlphaSift hotspot themes on demand', async () => {
    getAlphaSiftStatus.mockResolvedValueOnce({
      enabled: true,
      available: true,
      installSpecIsDefault: true,
    });
    getHotspots
      .mockResolvedValueOnce({
        enabled: true,
        provider: 'akshare',
        providerUsed: 'akshare',
        hotspots: [],
        hotspotCount: 0,
        cacheUsed: true,
        cachedAt: '2026-06-07T08:00:00Z',
      })
      .mockResolvedValueOnce({
        enabled: true,
        provider: 'akshare',
        providerUsed: 'akshare',
        hotspots: [
          {
            topic: 'AI算力',
            name: 'AI算力',
            heatScore: 88,
            trendScore: 12,
            persistenceScore: 66,
            changePct: 4.2,
            stage: '加速主升',
            sampleStockCount: 8,
            leaders: ['中际旭创', '工业富联'],
          },
        ],
        hotspotCount: 1,
      });

    render(<StockScreeningPage />);

    expect(await screen.findByText('选股已开启')).toBeInTheDocument();
    await waitFor(() => expect(getHotspots).toHaveBeenCalledWith({ provider: 'akshare', top: 12, refresh: false }));
    expect(getHotspotDetail).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: /展开热点题材/ }));
    fireEvent.click(screen.getByRole('button', { name: /刷新热点题材/ }));

    await waitFor(() => expect(getHotspots).toHaveBeenCalledWith({ provider: 'akshare', top: 12, refresh: true }));
    fireEvent.click(await screen.findByRole('button', { name: /AI算力/ }));
    await waitFor(() => expect(getHotspotDetail).toHaveBeenCalledWith({ topic: 'AI算力', provider: 'akshare', refresh: false }));
    await waitFor(() => expect(screen.getAllByText('AI算力').length).toBeGreaterThan(0));
    expect(screen.getByText('强势领先')).toBeInTheDocument();
    expect(screen.getByText(/中际旭创、工业富联/)).toBeInTheDocument();
    expect(screen.getByText(/覆盖 8 股/)).toBeInTheDocument();
    expect(await screen.findByText('发酵时间线')).toBeInTheDocument();
    expect(screen.getByText('标准题材：算力')).toBeInTheDocument();
    expect(screen.getByText('质量 stale')).toBeInTheDocument();
    expect(screen.getByText('缓存回退 2.5h')).toBeInTheDocument();
    expect(screen.getByText('详情数据已降级，展开查看原因')).toBeInTheDocument();
    expect(screen.getByText(/缺失字段：live_stocks/)).toBeInTheDocument();
    expect(screen.getByText('盘中发酵')).toBeInTheDocument();
    expect(screen.getByText('概念股')).toBeInTheDocument();
    expect(screen.getByText('中际旭创')).toBeInTheDocument();
    expect(screen.getByText(/来源 last_good_cache\.leader_stocks · 置信 65% · 回退/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: '分析 中际旭创' }));
    expect(navigate).toHaveBeenCalledWith('/', {
      state: {
        stockCode: '300000',
        stockName: '中际旭创',
        autoAnalyze: true,
        selectionSource: 'alphasift_hotspot',
      },
    });
  });

  it('localizes backend hotspot no-cache hint on initial load', async () => {
    getAlphaSiftStatus.mockResolvedValueOnce({
      enabled: true,
      available: true,
      installSpecIsDefault: true,
    });
    getHotspots.mockResolvedValueOnce({
      enabled: true,
      provider: 'akshare',
      providerUsed: 'akshare',
      hotspots: [],
      hotspotCount: 0,
      message: 'No cached AlphaSift hotspot snapshot. Click refresh to fetch live hotspots.',
    });

    render(<StockScreeningPage />);

    expect(await screen.findByText('暂无缓存热点题材，展开后可点击刷新拉取实时数据。')).toBeInTheDocument();
    expect(screen.queryByText(/No cached AlphaSift hotspot snapshot/)).not.toBeInTheDocument();
  });

  it('shows backend hotspot empty message before raw source diagnostics', async () => {
    getAlphaSiftStatus.mockResolvedValueOnce({
      enabled: true,
      available: true,
      installSpecIsDefault: true,
    });
    getHotspots.mockResolvedValueOnce({
      enabled: true,
      provider: 'akshare',
      providerUsed: 'DsaEastMoneyHotspotProvider',
      hotspots: [],
      hotspotCount: 0,
      sourceErrors: ['eastmoney_hotspot_unavailable', "RemoteDisconnected('Remote end closed connection without response')"],
      message: '热点源连接中断，暂无可用缓存。',
    });

    render(<StockScreeningPage />);

    expect(await screen.findByText('热点源连接中断，暂无可用缓存。')).toBeInTheDocument();
    expect(screen.queryByText(/RemoteDisconnected/)).not.toBeInTheDocument();
  });

  it('prefers merged hotspot route summaries over raw timeline items', async () => {
    getAlphaSiftStatus.mockResolvedValueOnce({
      enabled: true,
      available: true,
      installSpecIsDefault: true,
    });
    getHotspots.mockResolvedValueOnce({
      enabled: true,
      provider: 'akshare',
      providerUsed: 'akshare',
      hotspots: [{ topic: 'AI算力', name: 'AI算力', heatScore: 88, stage: '加速主升' }],
      hotspotCount: 1,
    });
    getHotspotDetail.mockResolvedValueOnce({
      enabled: true,
      provider: 'akshare',
      topic: 'AI算力',
      name: 'AI算力',
      summary: 'AI算力 当前热点详情。',
      route: [{ title: 'route-summary', description: 'compact route summary', source: 'news_search' }],
      timeline: [{ title: 'raw-timeline', description: 'full raw timeline text should stay hidden', source: 'raw_news' }],
      stocks: [],
      stockCount: 0,
    });

    render(<StockScreeningPage />);

    await waitFor(() => expect(getHotspots).toHaveBeenCalledWith({ provider: 'akshare', top: 12, refresh: false }));
    fireEvent.click(screen.getByRole('button', { name: /展开热点题材/ }));
    fireEvent.click(await screen.findByRole('button', { name: /AI算力/ }));

    expect(await screen.findByText('route-summary')).toBeInTheDocument();
    expect(screen.getByText('compact route summary')).toBeInTheDocument();
    expect(screen.queryByText('raw-timeline')).not.toBeInTheDocument();
    expect(screen.queryByText('full raw timeline text should stay hidden')).not.toBeInTheDocument();
  });

  it('uses prefetched hotspot details from the hotspot list response', async () => {
    getAlphaSiftStatus.mockResolvedValueOnce({
      enabled: true,
      available: true,
      installSpecIsDefault: true,
    });
    getHotspots.mockResolvedValueOnce({
      enabled: true,
      provider: 'akshare',
      providerUsed: 'akshare',
      hotspots: [{ topic: 'Moly', name: 'Moly', heatScore: 96, stage: 'warming' }],
      hotspotCount: 1,
      details: {
        Moly: {
          enabled: true,
          provider: 'akshare',
          topic: 'Moly',
          name: 'Moly',
          summary: 'Moly event summary',
          route: [{ title: 'prefetched catalyst', description: 'substitution drove the theme', source: 'news_search' }],
          stocks: [{ code: '603799', name: 'Moly Leader', role: 'leader', hotStockScore: 90 }],
          stockCount: 1,
        },
      },
    });

    render(<StockScreeningPage />);

    await waitFor(() => expect(getHotspots).toHaveBeenCalledWith({ provider: 'akshare', top: 12, refresh: false }));
    fireEvent.click(screen.getByRole('button', { name: /展开热点题材/ }));
    fireEvent.click(await screen.findByRole('button', { name: /Moly/ }));

    expect(await screen.findByText('prefetched catalyst')).toBeInTheDocument();
    expect(screen.getByText('substitution drove the theme')).toBeInTheDocument();
    expect(screen.getByText('Moly Leader')).toBeInTheDocument();
    expect(getHotspotDetail).not.toHaveBeenCalled();
  });

  it('loads selected hotspot detail once when switching themes', async () => {
    getAlphaSiftStatus.mockResolvedValueOnce({
      enabled: true,
      available: true,
      installSpecIsDefault: true,
    });
    getHotspots.mockResolvedValueOnce({
      enabled: true,
      provider: 'akshare',
      providerUsed: 'akshare',
      hotspots: [
        {
          topic: 'AI算力',
          name: 'AI算力',
          heatScore: 88,
          stage: '加速主升',
        },
        {
          topic: '机器人执行器',
          name: '机器人执行器',
          heatScore: 80,
          stage: '轮动扩散',
        },
      ],
      hotspotCount: 2,
    });

    render(<StockScreeningPage />);

    expect(await screen.findByText('选股已开启')).toBeInTheDocument();
    await waitFor(() => expect(getHotspots).toHaveBeenCalledWith({ provider: 'akshare', top: 12, refresh: false }));
    expect(getHotspotDetail).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: /展开热点题材/ }));
    fireEvent.click(screen.getByRole('button', { name: /AI算力/ }));
    await waitFor(() => expect(getHotspotDetail).toHaveBeenCalledWith({ topic: 'AI算力', provider: 'akshare', refresh: false }));
    expect(getHotspotDetail).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByRole('button', { name: /机器人执行器/ }));

    await waitFor(() =>
      expect(getHotspotDetail).toHaveBeenLastCalledWith({ topic: '机器人执行器', provider: 'akshare', refresh: false }),
    );
    await new Promise((resolve) => window.setTimeout(resolve, 0));
    expect(getHotspotDetail).toHaveBeenCalledTimes(2);
  });

  it('clears loaded hotspot detail while loading a different theme', async () => {
    getAlphaSiftStatus.mockResolvedValueOnce({
      enabled: true,
      available: true,
      installSpecIsDefault: true,
    });
    getHotspots.mockResolvedValueOnce({
      enabled: true,
      provider: 'akshare',
      providerUsed: 'akshare',
      hotspots: [
        {
          topic: 'AI算力',
          name: 'AI算力',
          heatScore: 88,
          stage: '加速主升',
        },
        {
          topic: '机器人执行器',
          name: '机器人执行器',
          heatScore: 80,
          stage: '轮动扩散',
        },
      ],
      hotspotCount: 2,
    });

    const robotDetail = createDeferred<unknown>();
    getHotspotDetail
      .mockResolvedValueOnce({
        enabled: true,
        provider: 'akshare',
        topic: 'AI算力',
        name: 'AI算力',
        summary: 'AI算力 盘中发酵。',
        route: [{ title: '盘中发酵', description: '出现大笔买入。', source: 'eastmoney_board_change' }],
        stocks: [{ code: '300000', name: '中际旭创', role: '核心龙头', hotStockScore: 88 }],
        stockCount: 1,
      })
      .mockImplementationOnce(({ topic }: { topic: string }) => {
        if (topic === '机器人执行器') {
          return robotDetail.promise;
        }
        return Promise.reject(new Error(`unexpected topic: ${topic}`));
      });

    render(<StockScreeningPage />);

    expect(await screen.findByText('选股已开启')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /展开热点题材/ }));
    fireEvent.click(await screen.findByRole('button', { name: /AI算力/ }));
    expect(await screen.findByText('盘中发酵')).toBeInTheDocument();
    expect(screen.getByText('中际旭创')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /机器人执行器/ }));

    await waitFor(() =>
      expect(getHotspotDetail).toHaveBeenLastCalledWith({ topic: '机器人执行器', provider: 'akshare', refresh: false }),
    );
    expect(screen.getAllByText('机器人执行器').length).toBeGreaterThan(0);
    expect(screen.getByText('正在读取发酵路线与概念股...')).toBeInTheDocument();
    expect(screen.queryByText('盘中发酵')).not.toBeInTheDocument();
    expect(screen.queryByText('中际旭创')).not.toBeInTheDocument();

    await act(async () => {
      robotDetail.resolve({
        enabled: true,
        provider: 'akshare',
        topic: '机器人执行器',
        name: '机器人执行器',
        summary: '机器人执行器 继续发酵。',
        route: [{ title: '机器人发酵', description: '执行器链条扩散。', source: 'eastmoney_board_change' }],
        stocks: [{ code: '300111', name: '机器人龙头', role: '核心龙头', hotStockScore: 86 }],
        stockCount: 1,
      });
    });

    expect(await screen.findByText('机器人发酵')).toBeInTheDocument();
    expect(screen.getByText('机器人龙头')).toBeInTheDocument();
  });

  it('ignores stale hotspot detail responses when switching themes', async () => {
    getAlphaSiftStatus.mockResolvedValueOnce({
      enabled: true,
      available: true,
      installSpecIsDefault: true,
    });
    getHotspots.mockResolvedValueOnce({
      enabled: true,
      provider: 'akshare',
      providerUsed: 'akshare',
      hotspots: [
        {
          topic: 'AI算力',
          name: 'AI算力',
          heatScore: 88,
          stage: '加速主升',
        },
        {
          topic: '机器人执行器',
          name: '机器人执行器',
          heatScore: 80,
          stage: '轮动扩散',
        },
      ],
      hotspotCount: 2,
    });

    const aiDetail = createDeferred<unknown>();
    const robotDetail = createDeferred<unknown>();
    getHotspotDetail.mockImplementation(({ topic }: { topic: string }) => {
      if (topic === 'AI算力') {
        return aiDetail.promise;
      }
      if (topic === '机器人执行器') {
        return robotDetail.promise;
      }
      return Promise.reject(new Error(`unexpected topic: ${topic}`));
    });

    render(<StockScreeningPage />);

    expect(await screen.findByText('选股已开启')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /展开热点题材/ }));
    fireEvent.click(await screen.findByRole('button', { name: /AI算力/ }));
    await waitFor(() => expect(getHotspotDetail).toHaveBeenCalledWith({ topic: 'AI算力', provider: 'akshare', refresh: false }));

    fireEvent.click(screen.getByRole('button', { name: /机器人执行器/ }));

    await waitFor(() =>
      expect(getHotspotDetail).toHaveBeenLastCalledWith({ topic: '机器人执行器', provider: 'akshare', refresh: false }),
    );
    await act(async () => {
      robotDetail.resolve({
        enabled: true,
        provider: 'akshare',
        topic: '机器人执行器',
        name: '机器人执行器',
        summary: '机器人执行器 继续发酵。',
        route: [{ title: '机器人发酵', description: '执行器链条扩散。', source: 'eastmoney_board_change' }],
        stocks: [{ code: '300111', name: '机器人龙头', role: '核心龙头', hotStockScore: 86 }],
        stockCount: 1,
      });
    });

    expect(await screen.findByText('机器人发酵')).toBeInTheDocument();

    await act(async () => {
      aiDetail.resolve({
        enabled: true,
        provider: 'akshare',
        topic: 'AI算力',
        name: 'AI算力',
        summary: 'AI算力 旧响应。',
        route: [{ title: 'AI旧发酵', description: '旧请求晚到。', source: 'eastmoney_board_change' }],
        stocks: [{ code: '300000', name: '中际旭创', role: '核心龙头', hotStockScore: 88 }],
        stockCount: 1,
      });
    });

    expect(screen.getByText('机器人发酵')).toBeInTheDocument();
    expect(screen.getByText('机器人龙头')).toBeInTheDocument();
    expect(screen.queryByText('AI旧发酵')).not.toBeInTheDocument();
    expect(screen.queryByText('中际旭创')).not.toBeInTheDocument();
  });

  it('reloads selected hotspot detail when refreshed themes keep the same topic', async () => {
    getAlphaSiftStatus.mockResolvedValueOnce({
      enabled: true,
      available: true,
      installSpecIsDefault: true,
    });
    getHotspots
      .mockResolvedValueOnce({
        enabled: true,
        provider: 'akshare',
        providerUsed: 'akshare',
        hotspots: [
          {
            topic: 'AI算力',
            name: 'AI算力',
            heatScore: 88,
            stage: '加速主升',
          },
          {
            topic: '机器人执行器',
            name: '机器人执行器',
            heatScore: 80,
            stage: '轮动扩散',
          },
        ],
        hotspotCount: 2,
      })
      .mockResolvedValueOnce({
        enabled: true,
        provider: 'akshare',
        providerUsed: 'akshare',
        hotspots: [
          {
            topic: 'AI算力',
            name: 'AI算力',
            heatScore: 91,
            stage: '高位发酵',
          },
        ],
        hotspotCount: 1,
      });
    getHotspotDetail
      .mockResolvedValueOnce({
        enabled: true,
        provider: 'akshare',
        topic: 'AI算力',
        name: 'AI算力',
        summary: 'AI算力 盘中发酵。',
        route: [{ title: '盘中发酵', description: '出现大笔买入。', source: 'eastmoney_board_change' }],
        stocks: [{ code: '300000', name: '中际旭创', role: '核心龙头', hotStockScore: 88 }],
        stockCount: 1,
      })
      .mockResolvedValueOnce({
        enabled: true,
        provider: 'akshare',
        topic: 'AI算力',
        name: 'AI算力',
        summary: 'AI算力 刷新后继续发酵。',
        route: [{ title: '刷新发酵', description: '刷新后仍在榜内。', source: 'eastmoney_board_change' }],
        stocks: [{ code: '601138', name: '工业富联', role: '核心龙头', hotStockScore: 90 }],
        stockCount: 1,
      });

    render(<StockScreeningPage />);

    expect(await screen.findByText('选股已开启')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /展开热点题材/ }));
    fireEvent.click(await screen.findByRole('button', { name: /AI算力/ }));
    await waitFor(() => expect(getHotspotDetail).toHaveBeenCalledTimes(1));

    fireEvent.click(screen.getByRole('button', { name: /刷新热点题材/ }));

    await waitFor(() => expect(getHotspots).toHaveBeenCalledWith({ provider: 'akshare', top: 12, refresh: true }));
    await waitFor(() => expect(getHotspotDetail).toHaveBeenCalledTimes(2));
    expect(getHotspotDetail).toHaveBeenLastCalledWith({ topic: 'AI算力', provider: 'akshare', refresh: true });
    expect(await screen.findByText('刷新发酵')).toBeInTheDocument();
    expect(screen.getByText('工业富联')).toBeInTheDocument();
  });

  it('keeps existing hotspot cards when manual refresh fails', async () => {
    getAlphaSiftStatus.mockResolvedValueOnce({
      enabled: true,
      available: true,
      installSpecIsDefault: true,
    });
    getHotspots
      .mockResolvedValueOnce({
        enabled: true,
        provider: 'akshare',
        providerUsed: 'akshare',
        hotspots: [
          {
            topic: 'AI算力',
            name: 'AI算力',
            heatScore: 88,
            trendScore: 12,
            persistenceScore: 66,
            changePct: 4.2,
            stage: '加速主升',
            sampleStockCount: 8,
            leaders: ['中际旭创', '工业富联'],
          },
        ],
        hotspotCount: 1,
      })
      .mockRejectedValueOnce(new Error('manual refresh failed'));

    render(<StockScreeningPage />);

    expect(await screen.findByText('选股已开启')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /展开热点题材/ }));
    expect(await screen.findByText('强势领先')).toBeInTheDocument();
    expect(screen.getByText(/中际旭创、工业富联/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /刷新热点题材/ }));

    await waitFor(() => expect(getHotspots).toHaveBeenCalledWith({ provider: 'akshare', top: 12, refresh: true }));
    expect(await screen.findByText(/manual refresh failed/)).toBeInTheDocument();
    expect(screen.getByText('强势领先')).toBeInTheDocument();
    expect(screen.getByText(/中际旭创、工业富联/)).toBeInTheDocument();
    expect(screen.queryByText(/点击刷新后会拉取热点概念/)).not.toBeInTheDocument();
  });

  it('shows input strategy when strategy is not in preset list', async () => {
    getAlphaSiftStatus.mockResolvedValueOnce({
      enabled: true,
      available: true,
      installSpecIsDefault: true,
    });
    screenStocks.mockResolvedValue({
      enabled: true,
      candidates: [],
      candidateCount: 0,
    });

    render(<StockScreeningPage />);

    expect(await screen.findByText('选股已开启')).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText('策略参数'), {
      target: { value: 'custom_strategy_alpha' },
    });

    expect(screen.getByDisplayValue('custom_strategy_alpha')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /运行选股/ }));
    await waitFor(() => expect(screenStocks).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(screen.getByText(/自定义策略 \(custom_strategy_alpha\)/)).toBeInTheDocument());
  });

  it('uses supported AlphaSift strategy ids and cn market', async () => {
    getStrategies.mockResolvedValueOnce({
      enabled: true,
      strategies: [
        { id: 'balanced_alpha', name: '平衡选股', description: 'desc', category: '框架' },
        { id: 'capital_heat', name: '资金热度', description: 'desc', category: '动量' },
        { id: 'dual_low', name: '双低', description: 'desc', category: '价值' },
        { id: 'oversold_reversal', name: '超跌', description: 'desc', category: '反转' },
        { id: 'shrink_pullback', name: '缩量回踩', description: 'desc', category: '趋势' },
      ],
      strategyCount: 5,
    });
    getAlphaSiftStatus.mockResolvedValueOnce({
      enabled: true,
      available: true,
      installSpecIsDefault: true,
    });
    screenStocks.mockResolvedValue({
      enabled: true,
      candidates: [],
      candidateCount: 0,
    });

    render(<StockScreeningPage />);

    expect(await screen.findByText('选股已开启')).toBeInTheDocument();

    const marketSelect = screen.getByLabelText('市场') as HTMLSelectElement;
    expect(Array.from(marketSelect.options).map((option) => option.value)).toEqual(['cn']);

    [
      ['平衡选股', 'balanced_alpha'],
      ['资金热度', 'capital_heat'],
      ['超跌', 'oversold_reversal'],
      ['缩量回踩', 'shrink_pullback'],
    ].forEach(([label, id]) => {
      fireEvent.click(screen.getByRole('button', { name: new RegExp(label) }));
      expect(screen.getByDisplayValue(id)).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole('button', { name: /运行选股/ }));
    await waitFor(() => expect(screenStocks).toHaveBeenCalledTimes(1));
    expect(screenStocks).toHaveBeenCalledWith({
      market: 'cn',
      strategy: 'shrink_pullback',
      maxResults: 3,
      engine: 'external',
    });
  });

  it('clears previous screening candidates when strategy changes', async () => {
    getStrategies.mockResolvedValueOnce({
      enabled: true,
      strategies: [
        { id: 'dual_low', name: '双低选股', description: 'desc', category: '价值' },
        { id: 'capital_heat', name: '资金热度', description: 'desc', category: '动量' },
      ],
      strategyCount: 2,
    });
    getAlphaSiftStatus.mockResolvedValueOnce({
      enabled: true,
      available: true,
      installSpecIsDefault: true,
    });
    screenStocks.mockResolvedValueOnce({
      enabled: true,
      candidates: [
        {
          rank: 1,
          code: '000001',
          name: '旧策略股票',
          score: 88.5,
          reason: 'old result',
          raw: {},
        },
      ],
      candidateCount: 1,
    });

    render(<StockScreeningPage />);

    expect(await screen.findByText('选股已开启')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /运行选股/ }));

    expect(await screen.findByText('旧策略股票')).toBeInTheDocument();
    expect(screen.getByText('选股完成')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /资金热度/ }));

    expect(screen.queryByText('旧策略股票')).not.toBeInTheDocument();
    expect(screen.getByText('等待运行')).toBeInTheDocument();
    expect(screen.getByText('当前策略：资金热度 · A 股')).toBeInTheDocument();
  });

  it('restores an in-flight screening task after remounting the page', async () => {
    getAlphaSiftStatus.mockResolvedValue({
      enabled: true,
      available: true,
      installSpecIsDefault: true,
    });
    screenStocks.mockResolvedValueOnce({
      enabled: true,
      candidates: [
        {
          rank: 1,
          code: '000001',
          name: '恢复后的候选',
          score: 88.5,
          reason: 'restored result',
          raw: {},
        },
      ],
      candidateCount: 1,
    });
    getScreenTask
      .mockResolvedValueOnce({
        taskId: 'screen-task-1',
        traceId: 'screen-task-1',
        status: 'processing',
        progress: 35,
        message: '正在执行 AlphaSift 选股',
        result: null,
      })
      .mockResolvedValueOnce({
        taskId: 'screen-task-1',
        traceId: 'screen-task-1',
        status: 'completed',
        progress: 100,
        message: '任务执行完成',
        result: {
          enabled: true,
          candidates: [
            {
              rank: 1,
              code: '000001',
              name: '恢复后的候选',
              score: 88.5,
              reason: 'restored result',
              raw: {},
            },
          ],
          candidateCount: 1,
        },
      });

    const firstRender = render(<StockScreeningPage />);

    expect(await screen.findByText('选股已开启')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /运行选股/ }));

    expect(await screen.findByText('选股运行中')).toBeInTheDocument();
    expect(window.sessionStorage.getItem('dsa.alphasift.activeScreenTask.v1')).toContain('screen-task-1');

    firstRender.unmount();
    render(<StockScreeningPage />);

    expect(await screen.findByText('恢复后的候选')).toBeInTheDocument();
    expect(screen.getByText('选股完成')).toBeInTheDocument();
    expect(window.sessionStorage.getItem('dsa.alphasift.activeScreenTask.v1')).toBeNull();
  });

  it('keeps a restored screening task recoverable when status polling times out', async () => {
    getAlphaSiftStatus.mockResolvedValue({
      enabled: true,
      available: true,
      installSpecIsDefault: true,
    });
    window.sessionStorage.setItem('dsa.alphasift.activeScreenTask.v1', JSON.stringify({
      taskId: 'screen-task-1',
      market: 'cn',
      strategy: 'dual_low',
      maxResults: 3,
    }));
    getScreenTask.mockRejectedValueOnce(Object.assign(new Error('timeout of 30000ms exceeded'), {
      code: 'ECONNABORTED',
    }));

    render(<StockScreeningPage />);

    expect(await screen.findByText('选股任务运行中')).toBeInTheDocument();
    await waitFor(() => expect(getScreenTask).toHaveBeenCalledTimes(1));
    expect(screen.getByText('选股运行中')).toBeInTheDocument();
    expect(screen.getByText(/连接上游服务超时/)).toBeInTheDocument();
    expect(window.sessionStorage.getItem('dsa.alphasift.activeScreenTask.v1')).toContain('screen-task-1');
  });

  it('surfaces AlphaSift LLM fallback instead of showing empty LLM fields as normal', async () => {
    getAlphaSiftStatus.mockResolvedValueOnce({
      enabled: true,
      available: true,
      installSpecIsDefault: true,
    });
    screenStocks.mockResolvedValueOnce({
      enabled: true,
      candidates: [
        {
          rank: 1,
          code: '000001',
          name: '平安银行',
          score: 88.5,
          reason: '本地后置评分: value_quality',
          amount: 1042000000,
          factorScores: {
            value: 87.44,
            liquidity: 93.33,
          },
          raw: {},
        },
      ],
      candidateCount: 1,
      snapshotCount: 5193,
      afterFilterCount: 20,
      llmRanked: false,
      warnings: ['LLM ranking failed, falling back to screen_score: Missing gemini_api_key'],
    });

    render(<StockScreeningPage />);

    expect(await screen.findByText('选股已开启')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /运行选股/ }));

    expect(await screen.findByText('LLM 已降级')).toBeInTheDocument();
    expect(screen.getByText(/缺少可用 LLM API Key/)).toBeInTheDocument();
    expect(screen.queryByText(/Missing gemini_api_key/)).not.toBeInTheDocument();
    expect(screen.getByText('未重排')).toBeInTheDocument();
    expect(screen.getByText('本次 LLM 重排失败或未返回判断，当前展示的是本地因子评分结果。')).toBeInTheDocument();
    expect(screen.getByText('LLM 元数据未返回')).toBeInTheDocument();
    expect(screen.getAllByText('未返回（LLM 已降级）')).toHaveLength(2);
  });

  it('deduplicates AlphaSift snapshot fallback warnings and source errors', async () => {
    getAlphaSiftStatus.mockResolvedValueOnce({
      enabled: true,
      available: true,
      installSpecIsDefault: true,
    });
    screenStocks.mockResolvedValueOnce({
      enabled: true,
      candidates: [
        {
          rank: 1,
          code: '601919',
          name: '中远海控',
          score: 82.88,
          llmScore: 82,
          riskLevel: 'low',
          raw: {},
        },
      ],
      candidateCount: 1,
      llmRanked: true,
      warnings: ['Snapshot source fallback: tushare: tushare trade_cal returned no open trading days'],
      sourceErrors: ['tushare: tushare trade_cal returned no open trading days'],
    });

    render(<StockScreeningPage />);

    expect(await screen.findByText('选股已开启')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /运行选股/ }));

    expect(await screen.findByText('AlphaSift 提示')).toBeInTheDocument();
    expect(screen.getAllByText('数据源降级：tushare（交易日历暂无可用开市日）')).toHaveLength(1);
    expect(screen.queryByText(/trade_cal returned no open trading days/)).not.toBeInTheDocument();
  });

  it('sanitizes long AlphaSift source diagnostics and keeps the alert constrained', async () => {
    getAlphaSiftStatus.mockResolvedValueOnce({
      enabled: true,
      available: true,
      installSpecIsDefault: true,
    });
    screenStocks.mockResolvedValueOnce({
      enabled: true,
      candidates: [
        {
          rank: 1,
          code: '600016',
          name: '民生银行',
          score: 80.12,
          raw: {},
        },
      ],
      candidateCount: 1,
      llmRanked: true,
      warnings: [
        "Snapshot source fallback: efinance: HTTPConnectionPool(host='push2.eastmoney.com', port=80): Max retries exceeded with url: /api/qt/clist/get?pn=1&pz=200&po=1&fields=f12%2Cf14%2Cf2%2Cf3 (Caused by ProtocolError('Connection aborted.', RemoteDisconnected('Remote end closed connection without response')))",
        "Snapshot source fallback: akshare_em: ('Connection aborted.', RemoteDisconnected('Remote end closed connection without response'))",
      ],
    });

    render(<StockScreeningPage />);

    expect(await screen.findByText('选股已开启')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /运行选股/ }));

    const efinanceWarning = await screen.findByText('数据源降级：efinance（网络连接中断）');
    const alert = efinanceWarning.closest('[role="alert"]');
    expect(alert).toHaveClass('max-w-full');
    expect(efinanceWarning).toBeInTheDocument();
    expect(screen.getByText('数据源降级：akshare_em（网络连接中断）')).toBeInTheDocument();
    expect(screen.queryByText(/HTTPConnectionPool/)).not.toBeInTheDocument();
    expect(screen.queryByText(/\/api\/qt\/clist\/get/)).not.toBeInTheDocument();
    expect(screen.queryByText(/RemoteDisconnected/)).not.toBeInTheDocument();
  });

  it('shows DSA enrichment summary, news, and enrichment metadata', async () => {
    getAlphaSiftStatus.mockResolvedValueOnce({
      enabled: true,
      available: true,
      installSpecIsDefault: true,
    });
    screenStocks.mockResolvedValueOnce({
      enabled: true,
      candidates: [
        {
          rank: 1,
          code: '600519',
          name: '贵州茅台',
          score: 91.2,
          reason: 'AlphaSift pick',
          dsaAnalysisSummary: 'DSA行情：现价 1688，涨跌幅 1.2%；DSA新闻：贵州茅台最新公告',
          dsaNews: [{ title: '贵州茅台最新公告', source: '测试源' }],
          dsaContext: {
            enriched: true,
            warnings: ['stock_news_unavailable'],
          },
          raw: {},
        },
      ],
      candidateCount: 1,
      dsaEnrichment: {
        enabled: true,
        requestedCount: 1,
        enrichedCount: 1,
      },
    });

    render(<StockScreeningPage />);

    expect(await screen.findByText('选股已开启')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /运行选股/ }));

    expect(await screen.findByText('DSA增强：1 / 1')).toBeInTheDocument();

    expect(screen.getByText('DSA 增强摘要')).toBeInTheDocument();
    expect(screen.getByText(/DSA行情：现价 1688/)).toBeInTheDocument();
    expect(screen.getByText('DSA 新闻')).toBeInTheDocument();
    expect(screen.getByText('贵州茅台最新公告')).toBeInTheDocument();
    expect(screen.getByText('DSA 增强提示')).toBeInTheDocument();
    expect(screen.getByText('stock_news_unavailable')).toBeInTheDocument();
  });

  it('disables the builtin engine option while SCREENING_BUILTIN_ENABLED is off', async () => {
    getAlphaSiftStatus.mockResolvedValueOnce({
      enabled: true,
      available: true,
      installSpecIsDefault: true,
      builtin: { enabled: false, strategy: 'dual_low', strategyVersion: '1.2', market: 'cn' },
    });

    render(<StockScreeningPage />);

    expect(await screen.findByText('选股已开启')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /内置引擎/ })).toBeDisabled();
    expect(screen.getByText(/内置选股未启用/)).toBeInTheDocument();
  });

  it('switches to the builtin engine and submits engine=builtin with snapshot disclosure', async () => {
    getAlphaSiftStatus.mockResolvedValueOnce({
      enabled: true,
      available: true,
      installSpecIsDefault: true,
      engine: 'builtin',
      engineSource: 'screening_builtin_enabled',
      builtin: { enabled: true, engine: 'builtin', strategy: 'dual_low', strategyVersion: '1.2', market: 'cn' },
    });
    screenStocks.mockResolvedValueOnce({
      engine: 'builtin',
      runId: 'builtinrun01',
      strategy: 'dual_low',
      strategyVersion: '1.2',
      candidateCount: 1,
      candidates: [
        {
          rank: 1,
          code: '600000',
          name: '样本股份',
          score: 70.1,
          reason: '因子拆解（快照时点字段）：value 80.0',
          riskFlags: [],
          factorScores: { value: 80, stability: 70 },
          raw: {},
        },
      ],
      eligibleCount: 4800,
      afterFilterCount: 42,
      snapshotSource: 'akshare_em',
      snapshotObservedAt: '2026-12-18T10:30:00+08:00',
      snapshotFetchedAt: '2026-12-18T10:31:00+08:00',
      snapshotPhase: 'intraday',
      sessionDate: '2026-12-18',
      dataScope: '因子数据全部来自快照时点字段；pe_ttm 为东方财富 clist f115 市盈率 TTM 口径',
      funnel: [
        { stage: 'snapshot_rows', countIn: 5000, countOut: 5000 },
        { stage: 'hard_filter', countIn: 4800, countOut: 42 },
      ],
      degradation: ['snapshot_session_unknown: 快照会话状态未知，时点披露以观测时间为准'],
      llmRanked: false,
      rankingMode: 'factor',
    });

    render(<StockScreeningPage />);

    expect(await screen.findByText('选股已开启')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /内置引擎/ }));

    // 内置模式下策略卡来自服务端清单（兼容路径返回 pinned 策略）。
    expect(screen.getByText('Dual Low')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /运行选股/ }));

    await waitFor(() =>
      expect(startScreenTask).toHaveBeenCalledWith(
        expect.objectContaining({ engine: 'builtin', strategy: 'dual_low' })
      )
    );
    expect(await screen.findByText(/引擎：内置规则 v1\.2 · 规则排序（零生成调用）/)).toBeInTheDocument();
    expect(screen.getByText(/供应商观测 2026-12-18T10:30:00\+08:00/)).toBeInTheDocument();
    expect(screen.getByText(/抓取 2026-12-18T10:31:00\+08:00/)).toBeInTheDocument();
    expect(screen.getByText(/hard_filter：4800 → 42/)).toBeInTheDocument();
    expect(screen.getByText(/pe_ttm 为东方财富 clist f115 市盈率 TTM 口径/)).toBeInTheDocument();
    expect(screen.getByText('内置引擎提示')).toBeInTheDocument();
  });

  const builtinRerankStatus = () => ({
    enabled: true,
    available: true,
    installSpecIsDefault: true,
    engine: 'builtin',
    engineSource: 'screening_builtin_enabled',
    builtin: { enabled: true, engine: 'builtin', strategy: 'dual_low', strategyVersion: '1.2', market: 'cn' },
  });

  const builtinRerankResult = (rerank: unknown, llmRanked = false) => ({
    engine: 'builtin',
    runId: 'rerankrun01',
    strategy: 'dual_low',
    strategyVersion: '1.2',
    candidateCount: 1,
    candidates: [
      {
        rank: 1,
        code: '600036',
        name: '样本股份',
        score: 70.1,
        reason: '因子拆解（快照时点字段）：value 80.0',
        riskFlags: [],
        factorScores: { value: 80, stability: 70 },
        raw: {},
      },
    ],
    eligibleCount: 3,
    afterFilterCount: 3,
    snapshotSource: 'akshare_em',
    snapshotObservedAt: '2026-12-18T10:30:00+08:00',
    snapshotFetchedAt: '2026-12-18T10:31:00+08:00',
    snapshotPhase: 'intraday',
    sessionDate: '2026-12-18',
    dataScope: '因子数据全部来自快照时点字段',
    funnel: [],
    degradation: [],
    llmRanked,
    rankingMode: llmRanked ? 'model' : 'factor',
    rerank,
  });

  it('keeps model rerank off by default and passes the opt-in through only when checked', async () => {
    getAlphaSiftStatus.mockResolvedValueOnce(builtinRerankStatus());
    screenStocks.mockResolvedValueOnce(builtinRerankResult(null));

    render(<StockScreeningPage />);

    expect(await screen.findByText('选股已开启')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /内置引擎/ }));

    fireEvent.click(screen.getByRole('button', { name: /运行选股/ }));
    await waitFor(() =>
      expect(startScreenTask).toHaveBeenCalledWith(
        expect.objectContaining({ engine: 'builtin' })
      )
    );
    // true-only 请求形状：默认提交不携带 enable_model_rerank。
    const defaultPayload = startScreenTask.mock.calls.at(-1)?.[0] as Record<string, unknown>;
    expect(defaultPayload).not.toHaveProperty('enableModelRerank');
    expect(await screen.findByText(/规则排序（零生成调用）/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole('checkbox', { name: /模型重排/ }));
    fireEvent.click(screen.getByRole('button', { name: /运行选股/ }));
    await waitFor(() =>
      expect(startScreenTask).toHaveBeenLastCalledWith(
        expect.objectContaining({ engine: 'builtin', enableModelRerank: true })
      )
    );
  });

  it('renders the rerank disposition from the builtin result', async () => {
    getAlphaSiftStatus.mockResolvedValueOnce(builtinRerankStatus());
    screenStocks.mockResolvedValueOnce(
      builtinRerankResult(
        {
          status: 'applied',
          reason: '模型排序已采纳（规则分数与资格不变）',
          requestedCount: 1,
          model: 'test-model',
          summary: '回环排序',
        },
        true,
      ),
    );

    render(<StockScreeningPage />);

    expect(await screen.findByText('选股已开启')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /内置引擎/ }));
    fireEvent.click(screen.getByRole('button', { name: /运行选股/ }));
    expect(
      await screen.findByText(/模型重排已采用（test-model）：回环排序/)
    ).toBeInTheDocument();
    expect(screen.getByText(/引擎：内置规则 v1\.2 · 模型重排（已采用）/)).toBeInTheDocument();
    // 采用结果的结果介绍如实说明顺序来源与规则分事实。
    expect(
      screen.getByText(/候选顺序为已采用的模型重排结果，评分与因子披露仍来自内置固定规则/)
    ).toBeInTheDocument();
  });

  it('shows the fallback reason without machine status or the zero-request claim', async () => {
    getAlphaSiftStatus.mockResolvedValueOnce(builtinRerankStatus());
    // 后端不再把模型回退写入 generic degradation（typed rerank.reason 是
    // 唯一权威解释）；无关 baseline 降级保持原样可见。
    screenStocks.mockResolvedValueOnce({
      ...builtinRerankResult({
        status: 'fallback_truncated',
        reason: '模型响应终结状态不可确认为成功完成（finish_reason=length），拒绝采纳',
        requestedCount: 1,
        model: 'test-model',
        summary: '',
      }),
      degradation: [
        'snapshot_vendor_clock_age_hours=23.5: 供应商观测时点早于抓取墙钟',
      ],
    });

    render(<StockScreeningPage />);

    expect(await screen.findByText('选股已开启')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /内置引擎/ }));
    fireEvent.click(screen.getByRole('button', { name: /运行选股/ }));
    // 回退可能已经计费：不得声称「零生成调用」，机器状态码不面向用户。
    expect(await screen.findByText(/模型重排未采用：模型响应终结状态不可确认/)).toBeInTheDocument();
    expect(await screen.findByText(/规则排序＋未采纳/)).toBeInTheDocument();
    expect(screen.queryByText(/零生成调用/)).not.toBeInTheDocument();
    expect(screen.queryByText(/fallback_truncated/)).not.toBeInTheDocument();
    // 机器编码的回退条目不再在 generic 降级区重复出现；baseline 降级保留。
    expect(screen.queryByText(/model_rerank_fallback_truncated/)).not.toBeInTheDocument();
    expect(screen.getAllByText(/模型响应终结状态不可确认为成功完成/)).toHaveLength(1);
    expect(
      screen.getByText(/供应商观测时点早于抓取墙钟/)
    ).toBeInTheDocument();
  });

  const _builtinUiStatus = (builtinEnabled: boolean) => ({
    enabled: false,
    available: false,
    installSpecIsDefault: true,
    builtin: {
      enabled: builtinEnabled,
      engine: 'builtin',
      strategy: 'dual_low',
      strategyVersion: '1.2',
      market: 'cn',
    },
  });

  it('runs the builtin engine while external AlphaSift is disabled or unavailable', async () => {
    getAlphaSiftStatus.mockResolvedValueOnce(_builtinUiStatus(true));
    screenStocks.mockResolvedValueOnce({
      engine: 'builtin',
      runId: 'builtinrun02',
      strategyVersion: '1.2',
      candidateCount: 1,
      persisted: true,
      requestedMaxResults: 3,
      returnedCount: 1,
      candidates: [
        {
          rank: 1,
          code: '600000',
          name: '真实内置候选',
          screenScore: 72.1,
          finalScore: 70.1,
          peTtm: 6.2,
          factorScores: { value: 80, stability: 70 },
          missingFactors: ['activity'],
          reason: '因子拆解（快照时点字段）：value 80.0',
          riskFlags: [],
          portfolioFlags: [],
        },
      ],
      afterFilterCount: 1,
      qualificationCounts: {},
      factorDataCoverage: { value: 1, activity: 0 },
      degradation: [],
      llmRanked: false,
      funnel: [{ stage: 'returned', countIn: 1, countOut: 1 }],
    });

    render(<StockScreeningPage />);

    // 外部 AlphaSift disabled/unavailable：内置按钮仍可点
    expect(await screen.findByText('选股已开启')).toBeInTheDocument();
    const builtinButton = screen.getByRole('button', { name: /内置引擎/ });
    expect(builtinButton).toBeEnabled();
    fireEvent.click(builtinButton);
    fireEvent.click(screen.getByRole('button', { name: /运行选股/ }));

    // 真实内置形状渲染：无 raw、无 score 字段，展开不崩溃，显示 finalScore
    expect(await screen.findByText('真实内置候选')).toBeInTheDocument();
    expect(screen.getByText('70.10')).toBeInTheDocument();
    // 第一候选默认自动展开：软缺失披露与规则排序列直接可见
    expect(
      await screen.findByText('软因子缺失（按策略降级取中性分）：activity')
    ).toBeInTheDocument();
    expect(screen.getByText('—')).toBeInTheDocument(); // LLM 列规则排序
  });

  it('shows storage failure warning when builtin run is not persisted', async () => {
    getAlphaSiftStatus.mockResolvedValueOnce(_builtinUiStatus(true));
    screenStocks.mockResolvedValueOnce({
      engine: 'builtin',
      runId: 'builtinrun03',
      candidateCount: 0,
      persisted: false,
      candidates: [],
      afterFilterCount: 0,
      degradation: ['persist_failed: 运行结果未能落库（RuntimeError），本次结果不可回读、不可晋升'],
      llmRanked: false,
      funnel: [],
    });

    render(<StockScreeningPage />);
    await screen.findByText('选股已开启');
    fireEvent.click(screen.getByRole('button', { name: /内置引擎/ }));
    fireEvent.click(screen.getByRole('button', { name: /运行选股/ }));

    expect(await screen.findByText('本次运行无合格候选')).toBeInTheDocument();
    expect(screen.getByText(/存储失败：本次结果未能落库/)).toBeInTheDocument();
    expect(screen.getByText(/persist_failed/)).toBeInTheDocument();
  });

  it('renders completed empty result without AlphaSift call-to-action', async () => {
    getAlphaSiftStatus.mockResolvedValueOnce(_builtinUiStatus(true));
    screenStocks.mockResolvedValueOnce({
      engine: 'builtin',
      runId: 'builtinrun04',
      candidateCount: 0,
      persisted: true,
      candidates: [],
      afterFilterCount: 0,
      degradation: [],
      llmRanked: false,
      funnel: [],
    });

    render(<StockScreeningPage />);
    await screen.findByText('选股已开启');
    fireEvent.click(screen.getByRole('button', { name: /内置引擎/ }));
    fireEvent.click(screen.getByRole('button', { name: /运行选股/ }));

    expect(await screen.findByText('本次运行无合格候选')).toBeInTheDocument();
    expect(
      screen.queryByText('开启 AlphaSift 后点击“运行选股”生成候选列表。')
    ).not.toBeInTheDocument();
  });

  const renderBuiltinCandidates = async () => {
    getAlphaSiftStatus.mockResolvedValueOnce({
      enabled: true,
      available: true,
      installSpecIsDefault: true,
      engine: 'builtin',
      engineSource: 'screening_builtin_enabled',
      builtin: { enabled: true, engine: 'builtin', strategy: 'dual_low', strategyVersion: '1.2', market: 'cn' },
    });
    screenStocks.mockResolvedValueOnce({
      engine: 'builtin',
      runId: 'builtinrun01',
      strategy: 'dual_low',
      strategyVersion: '1.2',
      candidateCount: 2,
      persisted: true,
      candidates: [
        {
          rank: 1,
          code: '600000',
          name: '样本股份',
          score: 70.1,
          reason: '因子拆解',
          riskFlags: [],
          factorScores: { value: 80 },
        },
        {
          rank: 2,
          code: '000001',
          name: '平安银行',
          score: 68.5,
          reason: '因子拆解',
          riskFlags: [],
          factorScores: { value: 75 },
        },
      ],
      eligibleCount: 4800,
      afterFilterCount: 2,
      sessionDate: '2026-12-18',
      degradation: [],
      llmRanked: false,
      rankingMode: 'factor',
    });

    render(<StockScreeningPage />);
    await screen.findByText('选股已开启');
    fireEvent.click(screen.getByRole('button', { name: /内置引擎/ }));
    fireEvent.click(screen.getByRole('button', { name: /运行选股/ }));
    await screen.findByText('600000');
  };

  it('promotes selected builtin candidates to the watchlist with per-action feedback', async () => {
    await renderBuiltinCandidates();
    promoteCandidates.mockResolvedValueOnce({
      runId: 'builtinrun01',
      action: 'watchlist',
      sessionDate: '2026-12-18',
      items: [
        { code: '600000', requestedCode: '600000', status: 'added' },
        { code: '000001', requestedCode: '000001', status: 'duplicate' },
      ],
      addedCount: 1,
      submittedCount: 0,
      duplicateCount: 1,
      alreadyPromotedCount: 0,
      rejectedCount: 0,
    });

    fireEvent.click(screen.getByRole('checkbox', { name: '选择 600000' }));
    fireEvent.click(screen.getByRole('checkbox', { name: '选择 000001' }));
    fireEvent.click(screen.getByRole('button', { name: '加入自选' }));

    await waitFor(() =>
      expect(promoteCandidates).toHaveBeenCalledWith({
        runId: 'builtinrun01',
        action: 'watchlist',
        codes: ['600000', '000001'],
      })
    );
    expect(await screen.findByText(/新增 1 条 · 重复跳过 1/)).toBeInTheDocument();
  });

  it('submits selected builtin candidates for analysis and links to task progress', async () => {
    await renderBuiltinCandidates();
    promoteCandidates.mockResolvedValueOnce({
      runId: 'builtinrun01',
      action: 'analysis',
      sessionDate: '2026-12-18',
      items: [
        { code: '600000', requestedCode: '600000', status: 'submitted', taskId: 'task-abc' },
        { code: '999999', requestedCode: '999999', status: 'rejected', reason: 'not_in_run' },
      ],
      addedCount: 0,
      submittedCount: 1,
      duplicateCount: 0,
      alreadyPromotedCount: 0,
      rejectedCount: 1,
    });

    fireEvent.click(screen.getByRole('checkbox', { name: '选择 600000' }));
    fireEvent.click(screen.getByRole('button', { name: '提交分析' }));

    await waitFor(() =>
      expect(promoteCandidates).toHaveBeenCalledWith({
        runId: 'builtinrun01',
        action: 'analysis',
        codes: ['600000'],
      })
    );
    expect(await screen.findByText(/新提交 1 个任务/)).toBeInTheDocument();
    expect(screen.getByText(/task-abc/)).toBeInTheDocument();
    expect(screen.getByText(/到首页查看进度与报告/)).toBeInTheDocument();
    expect(screen.getByText(/999999（not_in_run）/)).toBeInTheDocument();
    expect(screen.getByText(/未晋升：/)).toBeInTheDocument();
  });

  it('caps selection at the promotion limit: select-all truncates, extra rows lock until deselection', async () => {
    const manyCandidates = Array.from({ length: 51 }, (_, index) => ({
      rank: index + 1,
      code: String(index + 1).padStart(6, '0'),
      name: `候选${index + 1}`,
      score: 60 + index * 0.1,
      reason: '因子拆解',
      riskFlags: [],
      factorScores: {},
    }));
    getAlphaSiftStatus.mockResolvedValueOnce({
      enabled: true,
      available: true,
      installSpecIsDefault: true,
      engine: 'builtin',
      engineSource: 'screening_builtin_enabled',
      builtin: { enabled: true, engine: 'builtin', strategy: 'dual_low', strategyVersion: '1.2', market: 'cn' },
    });
    screenStocks.mockResolvedValueOnce({
      engine: 'builtin',
      runId: 'builtinrun01',
      strategy: 'dual_low',
      strategyVersion: '1.2',
      candidateCount: 51,
      persisted: true,
      candidates: manyCandidates,
      eligibleCount: 60,
      afterFilterCount: 51,
      sessionDate: '2026-12-18',
      degradation: [],
      llmRanked: false,
      rankingMode: 'factor',
    });

    render(<StockScreeningPage />);
    await screen.findByText('选股已开启');
    fireEvent.click(screen.getByRole('button', { name: /内置引擎/ }));
    fireEvent.click(screen.getByRole('button', { name: /运行选股/ }));
    await screen.findByText('000001');

    // 全选截断到 50 并给出可读提示；第 51 行（排序最末的 000051）被锁定。
    fireEvent.click(screen.getByRole('checkbox', { name: '全选候选' }));
    expect(
      await screen.findByText(/晋升单次最多 50 条，全选取前 50/)
    ).toBeInTheDocument();
    expect(screen.getByRole('checkbox', { name: '选择 000051' })).toBeDisabled();
    expect(screen.getByText(/已选 50 \/ 51 条/)).toBeInTheDocument();

    // 取消勾选一行后，锁定行恢复可选。
    fireEvent.click(screen.getByRole('checkbox', { name: '选择 000001' }));
    expect(screen.getByRole('checkbox', { name: '选择 000051' })).toBeEnabled();
    fireEvent.click(screen.getByRole('checkbox', { name: '选择 000051' }));
    expect(screen.getByText(/已选 50 \/ 51 条/)).toBeInTheDocument();
  });

  it('clears stale promotion feedback and selection when a new run replaces results', async () => {
    await renderBuiltinCandidates();
    let releaseSecondRun: () => void = () => {};
    const secondRunGate = new Promise<void>((resolve) => {
      releaseSecondRun = resolve;
    });
    promoteCandidates.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          void secondRunGate.then(() =>
            resolve({
              runId: 'builtinrun01',
              action: 'watchlist',
              sessionDate: '2026-12-18',
              items: [{ code: '600000', requestedCode: '600000', status: 'added' }],
              addedCount: 1,
              submittedCount: 0,
              duplicateCount: 0,
              alreadyPromotedCount: 0,
              rejectedCount: 0,
            })
          );
        })
    );

    fireEvent.click(screen.getByRole('checkbox', { name: '选择 600000' }));
    fireEvent.click(screen.getByRole('button', { name: '加入自选' }));

    // 晋升请求飞行中启动一次新筛选：新结果替换当前 run，旧响应必须被丢弃。
    screenStocks.mockResolvedValueOnce({
      engine: 'builtin',
      runId: 'builtinrun02',
      strategy: 'dual_low',
      strategyVersion: '1.2',
      candidateCount: 1,
      persisted: true,
      candidates: [
        { rank: 1, code: '000001', name: '平安银行', score: 68.5, reason: '因子拆解', riskFlags: [], factorScores: {} },
      ],
      eligibleCount: 10,
      afterFilterCount: 1,
      sessionDate: '2026-12-18',
      degradation: [],
      llmRanked: false,
      rankingMode: 'factor',
    });
    fireEvent.click(screen.getByRole('button', { name: /运行选股/ }));
    expect(await screen.findByText(/builtinrun02/)).toBeInTheDocument();
    releaseSecondRun();

    await waitFor(() => expect(promoteCandidates).toHaveBeenCalledTimes(1));
    // 过期反馈不得覆盖新 run 的状态。
    expect(screen.queryByText(/新增 1 条/)).not.toBeInTheDocument();
    // 新 run 的选择已重置。
    expect(screen.getByRole('checkbox', { name: '选择 000001' })).not.toBeChecked();
  });

  const COMPAT_ENABLED_STATUS = {
    enabled: true,
    available: true,
    installSpecIsDefault: true,
    engine: 'builtin' as const,
    engineSource: 'alphasift_builtin_compat',
    builtin: { enabled: true, engine: 'builtin', strategy: 'dual_low', strategyVersion: '1.2', market: 'cn' },
  };

  it('applies effective status on enable so compat sessions submit builtin without external selector', async () => {
    // 真实 no-package 会话：初始 disabled，点击开启后仍按挂载前默认引擎
    // 提交会让 compat 下的 populated 策略以 engine=external 落到 424。
    getAlphaSiftStatus.mockResolvedValueOnce({
      enabled: false,
      available: false,
      installSpecIsDefault: true,
      builtin: { enabled: false, strategy: 'dual_low', strategyVersion: '1.2', market: 'cn' },
    });
    // enable() 内部已取得开启后 status 并返回：页面直接应用，无重复 GET。
    enableAlphaSift.mockResolvedValue(COMPAT_ENABLED_STATUS);

    render(<StockScreeningPage />);
    fireEvent.click(await screen.findByRole('button', { name: '开启 AlphaSift' }));

    // 开启后 status 应用生效：compat 下 external 选择器不可选。
    await waitFor(() => expect(enableAlphaSift).toHaveBeenCalledTimes(1));
    expect(getAlphaSiftStatus).toHaveBeenCalledTimes(1);
    expect(await screen.findByText('选股已开启')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'AlphaSift 引擎' })).toBeDisabled();
    expect(screen.getByRole('button', { name: /内置引擎/ })).toBeEnabled();

    fireEvent.click(screen.getByRole('button', { name: /运行选股/ }));
    await waitFor(() => expect(startScreenTask).toHaveBeenCalledTimes(1));
    expect(startScreenTask.mock.calls[0][0]).toMatchObject({ engine: 'builtin' });
    expect(getStrategies).toHaveBeenCalledWith({ engine: 'builtin' });
  });

  it('loads the selected engine catalog on switch with genuinely distinct ids', async () => {
    // 双 flag + 已装外部：基线从 /strategies 取真实外部目录，切换引擎后
    // 各自目录（ID 相异）都要保留渲染。
    getAlphaSiftStatus.mockResolvedValueOnce({
      enabled: true,
      available: true,
      installSpecIsDefault: true,
      engine: 'external',
      engineSource: 'external_adapter',
      builtin: { enabled: true, engine: 'builtin', strategy: 'dual_low', strategyVersion: '1.2', market: 'cn' },
    });
    getStrategies.mockImplementation(async (options?: { engine?: string }) =>
      options?.engine === 'builtin'
        ? {
            enabled: true,
            strategies: [{ id: 'dual_low', name: 'Dual Low', title: 'Dual Low', description: '内置', category: 'value', tag: 'value', tags: ['value'], marketScope: ['cn'] }],
            strategyCount: 1,
          }
        : {
            enabled: true,
            strategies: [{ id: 'custom_market_2026', name: 'Custom Market', title: 'Custom Market', description: '外部目录', category: 'custom', tag: 'custom', tags: ['custom'], marketScope: ['cn'] }],
            strategyCount: 1,
          },
    );

    render(<StockScreeningPage />);
    expect(await screen.findByText('Custom Market')).toBeInTheDocument();
    expect(getStrategies).toHaveBeenCalledWith({ engine: 'external' });

    fireEvent.click(screen.getByRole('button', { name: /内置引擎/ }));
    expect(await screen.findByText('Dual Low')).toBeInTheDocument();
    expect(screen.queryByText('Custom Market')).not.toBeInTheDocument();
    expect(getStrategies).toHaveBeenCalledWith({ engine: 'builtin' });

    fireEvent.click(screen.getByRole('button', { name: 'AlphaSift 引擎' }));
    expect(await screen.findByText('Custom Market')).toBeInTheDocument();
    expect(getStrategies).toHaveBeenLastCalledWith({ engine: 'external' });
  });

  const expiredTaskError = (taskId: string) =>
    Object.assign(new Error('Request failed with status code 404'), {
      response: {
        status: 404,
        data: {
          detail: {
            error: 'alphasift_screen_task_not_found',
            message: `选股任务 ${taskId} 不存在或已过期`,
          },
        },
      },
    });

  it.each([
    { label: 'no external package installed', available: false },
    { label: 'external package installed while flag off', available: true },
  ])(
    'builtin-only flag keeps hotspot controls usable and locks the external selector ($label)',
    async ({ available }) => {
      getAlphaSiftStatus.mockResolvedValueOnce({
        enabled: false,
        available,
        installSpecIsDefault: true,
        engine: 'builtin',
        engineSource: 'screening_builtin_enabled',
        builtin: { enabled: true, engine: 'builtin', strategy: 'dual_low', strategyVersion: '1.2', market: 'cn' },
      });
      getHotspots.mockResolvedValue({
        enabled: true,
        provider: 'akshare',
        providerUsed: 'akshare',
        hotspots: [{ topic: 'AI算力', name: 'AI算力', heatScore: 88, stage: '加速主升' }],
        hotspotCount: 1,
      });

      render(<StockScreeningPage />);

      // 聚合可用性：flag-only 下状态与热点目录预载不因外部形态缺位而禁用。
      expect(await screen.findByText('选股已开启')).toBeInTheDocument();
      await waitFor(() => expect(getStrategies).toHaveBeenCalled());
      expect(await screen.findByText('Dual Low')).toBeInTheDocument();
      await waitFor(() =>
        expect(getHotspots).toHaveBeenCalledWith({ provider: 'akshare', top: 12, refresh: false })
      );
      expect(screen.queryByText('AlphaSift 适配层不可用')).not.toBeInTheDocument();
      expect(screen.queryByText(/内置选股未启用/)).not.toBeInTheDocument();
      // builtin-only 显式 flag：内置已可用，不再显示旧 intro banner 与开启按钮。
      expect(screen.queryByText('AlphaSift 未开启')).not.toBeInTheDocument();
      expect(screen.queryByRole('button', { name: '开启 AlphaSift' })).not.toBeInTheDocument();
      // 外部选择器锁定：flag-only 下 enabled=false，即使适配层已装
      // （available=true，adapter installed）也不允许切到注定 424 的外部档位。
      expect(screen.getByRole('button', { name: 'AlphaSift 引擎' })).toBeDisabled();
      expect(screen.getByRole('button', { name: /内置引擎/ })).toBeEnabled();

      // 热点控件按聚合可用性开放：展开 + 刷新发出真实请求。
      fireEvent.click(screen.getByRole('button', { name: /展开热点题材/ }));
      const refreshButton = await screen.findByRole('button', { name: /刷新热点题材/ });
      expect(refreshButton).toBeEnabled();
      fireEvent.click(refreshButton);
      await waitFor(() =>
        expect(getHotspots).toHaveBeenCalledWith({ provider: 'akshare', top: 12, refresh: true })
      );
      expect(await screen.findByText('AI算力')).toBeInTheDocument();
    },
  );

  it('returns the form to the effective builtin profile when a restored external task expires', async () => {
    // 重启后 compat 会话：挂载恢复的 external 任务 404 过期。404 到达后
    // 表单回落到生效 builtin 档位与目录，禁止注定失败的 engine=external
    // 提交；外部选择器在 compat 下全程锁定。
    window.sessionStorage.setItem(
      'dsa.alphasift.activeScreenTask.v1',
      JSON.stringify({
        taskId: 'expired-ext-task',
        market: 'cn',
        strategy: 'custom_market_2026',
        maxResults: 3,
        engine: 'external',
      }),
    );
    getAlphaSiftStatus.mockResolvedValue(COMPAT_ENABLED_STATUS);
    getScreenTask.mockRejectedValue(expiredTaskError('expired-ext-task'));

    render(<StockScreeningPage />);

    expect(await screen.findByText(/服务端没有找到这次选股任务/)).toBeInTheDocument();
    await waitFor(() =>
      expect(getStrategies).toHaveBeenLastCalledWith({ engine: 'builtin' })
    );
    expect(screen.getByDisplayValue('dual_low')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'AlphaSift 引擎' })).toBeDisabled();
    const submit = screen.getByRole('button', { name: /运行选股/ });
    expect(submit).toBeEnabled();
    fireEvent.click(submit);
    await waitFor(() =>
      expect(startScreenTask).toHaveBeenCalledWith(
        expect.objectContaining({ engine: 'builtin', strategy: 'dual_low' })
      )
    );
  });

  it('aligns the form when status arrives after an expired restored task 404', async () => {
    // GET task 404 先到（生效档位未知，仅登记释放，不猜测档位）；status
    // 后到时按生效 builtin 档位对齐表单并加载正确目录。
    window.sessionStorage.setItem(
      'dsa.alphasift.activeScreenTask.v1',
      JSON.stringify({
        taskId: 'expired-ext-task',
        market: 'cn',
        strategy: 'custom_market_2026',
        maxResults: 3,
        engine: 'external',
      }),
    );
    const statusGate = createDeferred<unknown>();
    getAlphaSiftStatus.mockImplementation(() => statusGate.promise);
    getScreenTask.mockRejectedValue(expiredTaskError('expired-ext-task'));

    render(<StockScreeningPage />);

    expect(await screen.findByText(/服务端没有找到这次选股任务/)).toBeInTheDocument();
    // status 未到：外部提交能力未解锁，不得按过期任务引擎放行落单。
    expect(screen.getByRole('button', { name: /运行选股/ })).toBeDisabled();

    await act(async () => {
      statusGate.resolve(COMPAT_ENABLED_STATUS);
    });
    await waitFor(() =>
      expect(getStrategies).toHaveBeenLastCalledWith({ engine: 'builtin' })
    );
    expect(screen.getByDisplayValue('dual_low')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'AlphaSift 引擎' })).toBeDisabled();
    expect(screen.getByRole('button', { name: /运行选股/ })).toBeEnabled();
  });

  it('restored task keeps engine and strategy even when status resolves after the task', async () => {
    // GET task 先于 GET status 返回（已完成的外部自定义任务）：挂载期
    // status 处理不得按服务端默认覆盖任务引擎与目录归属。
    window.sessionStorage.setItem(
      'dsa.alphasift.activeScreenTask.v1',
      JSON.stringify({ taskId: 'restore-task-2', market: 'cn', strategy: 'custom_market_2026', maxResults: 3, engine: 'external' }),
    );
    getScreenTask.mockResolvedValue({
      taskId: 'restore-task-2',
      traceId: 'restore-task-2',
      status: 'completed',
      progress: 100,
      message: '任务执行完成',
      result: {
        engine: 'external',
        strategy: 'custom_market_2026',
        candidateCount: 1,
        candidates: [{ rank: 1, code: '000002', name: '样本', score: 60, reason: '外部目录候选', riskFlags: [], factorScores: {} }],
      },
    });
    getAlphaSiftStatus.mockResolvedValue({
      enabled: true,
      available: true,
      installSpecIsDefault: true,
      engine: 'builtin',
      engineSource: 'alphasift_builtin_compat',
      builtin: { enabled: true, engine: 'builtin', strategy: 'dual_low', strategyVersion: '1.2', market: 'cn' },
    });
    getStrategies.mockResolvedValue({
      enabled: true,
      strategies: [{ id: 'dual_low', name: 'Dual Low', title: 'Dual Low', description: '内置', category: 'value', tag: 'value', tags: ['value'], marketScope: ['cn'] }],
      strategyCount: 1,
    });

    render(<StockScreeningPage />);

    // status 后到：目录请求仍是任务引擎（external），策略身份保持自定义。
    await waitFor(() => expect(getStrategies).toHaveBeenCalled());
    expect(getStrategies).toHaveBeenCalledWith({ engine: 'external' });
    await waitFor(() => expect(screen.getByText('选股完成')).toBeInTheDocument());
    const strategyInput = screen.getByLabelText('策略参数') as HTMLInputElement;
    expect(strategyInput.value).toBe('custom_market_2026');
    expect(screen.getByText(/custom_market_2026/)).toBeInTheDocument();
  });

  it('keeps a restored custom task strategy while catalog loading replaces the list', async () => {
    window.sessionStorage.setItem(
      'dsa.alphasift.activeScreenTask.v1',
      JSON.stringify({ taskId: 'restore-task-1', market: 'cn', strategy: 'custom_market_2026', maxResults: 3, engine: 'external' }),
    );
    getAlphaSiftStatus.mockResolvedValueOnce({
      enabled: true,
      available: true,
      installSpecIsDefault: true,
      engine: 'external',
      engineSource: 'external_adapter',
      builtin: { enabled: true, engine: 'builtin', strategy: 'dual_low', strategyVersion: '1.2', market: 'cn' },
    });
    // 当前目录不含恢复任务的自定义策略 ID：身份不被重置为第一项。
    getStrategies.mockResolvedValue({
      enabled: true,
      strategies: [{ id: 'dual_low', name: 'Dual Low', title: 'Dual Low', description: '内置', category: 'value', tag: 'value', tags: ['value'], marketScope: ['cn'] }],
      strategyCount: 1,
    });
    getScreenTask.mockResolvedValue({
      taskId: 'restore-task-1',
      traceId: 'restore-task-1',
      status: 'running',
      progress: 40,
      message: '执行中',
      result: null,
    });

    render(<StockScreeningPage />);

    await waitFor(() => expect(getStrategies).toHaveBeenCalled());
    const strategyInput = screen.getByLabelText('策略参数') as HTMLInputElement;
    await waitFor(() => expect(strategyInput).not.toBeDisabled());
    expect(strategyInput.value).toBe('custom_market_2026');
  });
});
