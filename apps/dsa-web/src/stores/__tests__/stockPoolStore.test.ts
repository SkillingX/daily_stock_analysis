import { beforeEach, describe, expect, it, vi } from 'vitest';
import { analysisApi, DuplicateTaskError } from '../../api/analysis';
import { historyApi } from '../../api/history';
import type {
  HistoryListResponse,
  TaskInfo,
  TaskListResponse,
} from '../../types/analysis';
import { getRecentStartDate, getTodayInShanghai } from '../../utils/format';
import { useStockPoolStore } from '../stockPoolStore';

vi.mock('../../api/history', () => ({
  historyApi: {
    getList: vi.fn(),
    getDetail: vi.fn(),
    deleteRecords: vi.fn(),
    getStockBarList: vi.fn(),
  },
}));

vi.mock('../../api/analysis', async () => {
  const actual = await vi.importActual<typeof import('../../api/analysis')>('../../api/analysis');
  return {
    ...actual,
    analysisApi: {
      analyzeAsync: vi.fn(),
      getTasks: vi.fn(),
    },
  };
});

const historyItem = {
  id: 1,
  queryId: 'q-1',
  stockCode: '600519',
  stockName: '贵州茅台',
  sentimentScore: 82,
  operationAdvice: '买入',
  createdAt: '2026-03-18T08:00:00Z',
};

const historyReport = {
  meta: {
    id: 1,
    queryId: 'q-1',
    stockCode: '600519',
    stockName: '贵州茅台',
    reportType: 'detailed' as const,
    createdAt: '2026-03-18T08:00:00Z',
  },
  summary: {
    analysisSummary: '趋势维持强势',
    operationAdvice: '继续观察买点',
    trendPrediction: '短线震荡偏强',
    sentimentScore: 78,
  },
};

const marketReviewHistoryReport = {
  ...historyReport,
  meta: {
    ...historyReport.meta,
    id: 10,
    queryId: 'q-10',
    stockCode: '',
    stockName: '大盘复盘',
    reportType: 'market_review' as const,
  },
};

function createTask(overrides: Partial<TaskInfo> = {}): TaskInfo {
  return {
    taskId: 'task-1',
    stockCode: '600519',
    stockName: '贵州茅台',
    status: 'processing',
    progress: 50,
    reportType: 'detailed',
    createdAt: '2026-03-18T08:00:00Z',
    ...overrides,
  };
}

function createTaskListResponse(
  tasks: TaskInfo[],
  counts: Partial<Pick<TaskListResponse, 'pending' | 'processing' | 'total'>> = {},
): TaskListResponse {
  const pending = counts.pending ?? tasks.filter((task) => task.status === 'pending').length;
  const processing = counts.processing ?? tasks.filter((task) => task.status === 'processing').length;
  return {
    total: counts.total ?? tasks.length,
    pending,
    processing,
    tasks,
  };
}

function createDeferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

describe('stockPoolStore', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    useStockPoolStore.getState().resetDashboardState();
    vi.mocked(analysisApi.getTasks).mockResolvedValue(createTaskListResponse([]));
  });

  it('loads initial history and auto-selects the first report', async () => {
    vi.mocked(historyApi.getList).mockResolvedValue({
      total: 1,
      page: 1,
      limit: 20,
      items: [historyItem],
    });
    vi.mocked(historyApi.getDetail).mockResolvedValue(historyReport);

    await useStockPoolStore.getState().loadInitialHistory();

    const state = useStockPoolStore.getState();
    expect(state.historyItems).toHaveLength(1);
    expect(state.selectedReport?.meta.stockCode).toBe('600519');
    expect(state.isLoadingHistory).toBe(false);
    expect(state.isLoadingReport).toBe(false);
  });

  it('opens same-stock history trend and loads more records', async () => {
    const olderItem = {
      ...historyItem,
      id: 2,
      queryId: 'q-2',
      modelUsed: 'gemini/gemini-2.5-pro',
    };

    useStockPoolStore.setState({ selectedReport: historyReport });
    vi.mocked(historyApi.getList)
      .mockResolvedValueOnce({
        total: 2,
        page: 1,
        limit: 20,
        items: [historyItem],
      })
      .mockResolvedValueOnce({
        total: 2,
        page: 2,
        limit: 20,
        items: [olderItem],
      });

    await useStockPoolStore.getState().openHistoryTrend();

    let state = useStockPoolStore.getState();
    expect(state.isHistoryTrendOpen).toBe(true);
    expect(state.stockHistoryItems).toEqual([historyItem]);
    expect(state.stockHistoryHasMore).toBe(true);
    expect(historyApi.getList).toHaveBeenLastCalledWith({
      stockCode: '600519',
      page: 1,
      limit: 20,
    });

    await useStockPoolStore.getState().loadMoreStockHistory();

    state = useStockPoolStore.getState();
    expect(state.stockHistoryItems.map((item) => item.id)).toEqual([1, 2]);
    expect(state.stockHistoryHasMore).toBe(false);
    expect(historyApi.getList).toHaveBeenLastCalledWith({
      stockCode: '600519',
      page: 2,
      limit: 20,
    });
  });

  it('deduplicates same-stock trend records when loading more pages', async () => {
    const duplicateCurrentItem = {
      ...historyItem,
      id: 1,
      queryId: 'q-1',
    };
    const olderPageItem = {
      ...historyItem,
      id: 2,
      queryId: 'q-2',
      modelUsed: 'gemini/gemini-2.5-pro',
    };
    const thirdItem = {
      ...historyItem,
      id: 3,
      queryId: 'q-3',
      modelUsed: 'gemini/gemini-2.5-flash',
    };

    useStockPoolStore.setState({ selectedReport: historyReport });
    vi.mocked(historyApi.getList)
      .mockResolvedValueOnce({
        total: 3,
        page: 1,
        limit: 20,
        items: [olderPageItem],
      })
      .mockResolvedValueOnce({
        total: 3,
        page: 2,
        limit: 20,
        items: [duplicateCurrentItem, thirdItem],
      });

    await useStockPoolStore.getState().openHistoryTrend();
    await useStockPoolStore.getState().loadMoreStockHistory();

    const state = useStockPoolStore.getState();
    expect(state.stockHistoryItems.map((item) => item.id)).toEqual([1, 2, 3]);
  });

  it('does not inject the current report when it is outside the selected history time range', async () => {
    const oldSelectedReport = {
      ...historyReport,
      meta: {
        ...historyReport.meta,
        id: 5,
        queryId: 'q-old',
        createdAt: '2020-01-01T08:00:00Z',
      },
    };

    useStockPoolStore.setState({
      selectedReport: oldSelectedReport,
      stockHistoryFilters: {
        range: '30d',
        model: 'all',
        sort: 'desc',
      },
    });
    vi.mocked(historyApi.getList).mockResolvedValue({
      total: 1,
      page: 1,
      limit: 20,
      items: [
        {
          ...historyItem,
          id: 6,
          queryId: 'q-in-range',
          createdAt: '2026-03-18T08:00:00Z',
        },
      ],
    });

    await useStockPoolStore.getState().openHistoryTrend();

    const state = useStockPoolStore.getState();
    expect(state.stockHistoryItems).toHaveLength(1);
    expect(state.stockHistoryItems[0].id).toBe(6);
    expect(state.stockHistoryItems[0].id).not.toBe(5);
    expect(historyApi.getList).toHaveBeenCalledWith({
      stockCode: '600519',
      startDate: getRecentStartDate(30),
      endDate: getTodayInShanghai(),
      page: 1,
      limit: 20,
    });
  });

  it('loads market-review trend history when selecting a market-review report', async () => {
    const marketItem = {
      ...historyItem,
      id: 10,
      queryId: 'market-review-q-10',
      stockCode: 'MARKET',
      stockName: '大盘复盘',
      reportType: 'market_review' as const,
    };
    useStockPoolStore.setState({
      selectedReport: historyReport,
      isHistoryTrendOpen: true,
      stockHistoryItems: [{ ...historyItem, modelUsed: 'gemini/gemini-2.5-pro' }],
      stockHistoryTotal: 12,
      stockHistoryPage: 3,
      stockHistoryHasMore: true,
    });

    vi.mocked(historyApi.getList).mockResolvedValue({
      total: 1,
      page: 1,
      limit: 20,
      items: [marketItem],
    });
    vi.mocked(historyApi.getDetail).mockResolvedValue(marketReviewHistoryReport);

    await useStockPoolStore.getState().selectHistoryItem(1);

    const state = useStockPoolStore.getState();
    expect(state.selectedReport?.meta.reportType).toBe('market_review');
    expect(state.isHistoryTrendOpen).toBe(true);
    expect(state.stockHistoryItems).toEqual([marketItem]);
    expect(state.stockHistoryTotal).toBe(1);
    expect(state.stockHistoryPage).toBe(1);
    expect(state.stockHistoryHasMore).toBe(false);
    expect(state.isLoadingStockHistory).toBe(false);
    expect(state.isLoadingMoreStockHistory).toBe(false);
    expect(historyApi.getList).toHaveBeenCalledWith({
      stockCode: 'MARKET',
      reportType: 'market_review',
      page: 1,
      limit: 20,
    });
  });

  it('loads market review history through the dedicated MARKET filter', async () => {
    const marketItem = {
      ...historyItem,
      id: 10,
      queryId: 'market-review-q-10',
      stockCode: 'MARKET',
      stockName: '大盘复盘',
      reportType: 'market_review' as const,
      operationAdvice: '查看复盘',
      sentimentScore: 50,
    };
    vi.mocked(historyApi.getList).mockResolvedValue({
      total: 1,
      page: 1,
      limit: 10,
      items: [marketItem],
    });

    await useStockPoolStore.getState().loadMarketReviewHistory();

    const state = useStockPoolStore.getState();
    expect(state.marketReviewHistoryItems).toEqual([marketItem]);
    expect(state.marketReviewHistoryHasMore).toBe(false);
    expect(historyApi.getList).toHaveBeenCalledWith({
      stockCode: 'MARKET',
      reportType: 'market_review',
      page: 1,
      limit: 10,
    });
  });

  it('deduplicates market review history after silent refresh shifts pagination', async () => {
    const createMarketReviewItem = (id: number) => ({
      ...historyItem,
      id,
      queryId: `market-review-q-${id}`,
      stockCode: 'MARKET',
      stockName: '大盘复盘',
      reportType: 'market_review' as const,
    });
    const loadedItems = Array.from({ length: 20 }, (_, index) => createMarketReviewItem(index + 1));
    const newlyCompletedItem = createMarketReviewItem(21);

    useStockPoolStore.setState({
      marketReviewHistoryItems: loadedItems,
      marketReviewHistoryPage: 2,
      marketReviewHistoryHasMore: true,
    });
    vi.mocked(historyApi.getList)
      .mockResolvedValueOnce({
        total: 21,
        page: 1,
        limit: 10,
        items: [newlyCompletedItem, ...loadedItems.slice(0, 9)],
      })
      .mockResolvedValueOnce({
        total: 21,
        page: 3,
        limit: 10,
        items: [loadedItems[19]],
      });

    await useStockPoolStore.getState().refreshMarketReviewHistory(true);
    await useStockPoolStore.getState().loadMoreMarketReviewHistory();

    const state = useStockPoolStore.getState();
    expect(state.marketReviewHistoryItems.map((item) => item.id)).toEqual([
      21,
      ...Array.from({ length: 20 }, (_, index) => index + 1),
    ]);
    expect(state.marketReviewHistoryHasMore).toBe(false);
    expect(historyApi.getList).toHaveBeenLastCalledWith({
      stockCode: 'MARKET',
      reportType: 'market_review',
      page: 3,
      limit: 10,
    });
  });

  it('deletes the selected market review history record and clears the open market report', async () => {
    const marketItem = {
      ...historyItem,
      id: 10,
      queryId: 'market-review-q-10',
      stockCode: 'MARKET',
      stockName: '大盘复盘',
      reportType: 'market_review' as const,
    };
    useStockPoolStore.setState({
      marketReviewHistoryItems: [marketItem],
      selectedMarketReviewHistoryIds: [10],
      selectedReport: marketReviewHistoryReport,
    });

    vi.mocked(historyApi.deleteRecords).mockResolvedValue({ deleted: 1 });
    vi.mocked(historyApi.getList).mockResolvedValue({
      total: 0,
      page: 1,
      limit: 10,
      items: [],
    });

    await useStockPoolStore.getState().deleteSelectedMarketReviewHistory();

    const state = useStockPoolStore.getState();
    expect(historyApi.deleteRecords).toHaveBeenCalledWith([10]);
    expect(state.marketReviewHistoryItems).toEqual([]);
    expect(state.selectedMarketReviewHistoryIds).toEqual([]);
    expect(state.selectedReport).toBeNull();
  });

  it('deletes selected history and clears the selected report when nothing remains', async () => {
    useStockPoolStore.setState({
      historyItems: [historyItem],
      selectedHistoryIds: [1],
      selectedReport: historyReport,
    });

    vi.mocked(historyApi.deleteRecords).mockResolvedValue({ deleted: 1 });
    vi.mocked(historyApi.getList).mockResolvedValue({
      total: 0,
      page: 1,
      limit: 20,
      items: [],
    });

    await useStockPoolStore.getState().deleteSelectedHistory();

    const state = useStockPoolStore.getState();
    expect(state.historyItems).toHaveLength(0);
    expect(state.selectedHistoryIds).toHaveLength(0);
    expect(state.selectedReport).toBeNull();
    expect(historyApi.getList).toHaveBeenCalledTimes(1);
  });

  it('falls back to the next history report after deleting the currently selected item', async () => {
    const nextHistoryItem = {
      ...historyItem,
      id: 2,
      queryId: 'q-2',
      stockCode: 'AAPL',
      stockName: 'Apple',
    };
    const nextHistoryReport = {
      ...historyReport,
      meta: {
        ...historyReport.meta,
        id: 2,
        queryId: 'q-2',
        stockCode: 'AAPL',
        stockName: 'Apple',
      },
    };

    useStockPoolStore.setState({
      historyItems: [historyItem, nextHistoryItem],
      selectedHistoryIds: [1],
      selectedReport: historyReport,
    });

    vi.mocked(historyApi.deleteRecords).mockResolvedValue({ deleted: 1 });
    vi.mocked(historyApi.getList).mockResolvedValue({
      total: 1,
      page: 1,
      limit: 20,
      items: [nextHistoryItem],
    });
    vi.mocked(historyApi.getDetail).mockResolvedValue(nextHistoryReport);

    await useStockPoolStore.getState().deleteSelectedHistory();

    const state = useStockPoolStore.getState();
    expect(state.historyItems).toHaveLength(1);
    expect(state.historyItems[0].id).toBe(2);
    expect(state.selectedReport?.meta.id).toBe(2);
    expect(state.selectedReport?.meta.stockCode).toBe('AAPL');
  });

  it('surfaces duplicate task errors without replacing the dashboard error state', async () => {
    vi.mocked(analysisApi.analyzeAsync).mockRejectedValue(
      new DuplicateTaskError('600519', 'task-1', '股票 600519 正在分析中'),
    );

    useStockPoolStore.getState().setQuery('600519');
    await useStockPoolStore.getState().submitAnalysis();

    const state = useStockPoolStore.getState();
    expect(state.duplicateError).toContain('600519');
    expect(state.error).toBeNull();
    expect(state.isAnalyzing).toBe(false);
  });

  it('rejects obviously invalid mixed alphanumeric input before calling the API', async () => {
    useStockPoolStore.getState().setQuery('00aaaaa');

    await useStockPoolStore.getState().submitAnalysis();

    const state = useStockPoolStore.getState();
    expect(state.inputError).toBe('请输入有效的股票代码或股票名称');
    expect(state.isAnalyzing).toBe(false);
    expect(analysisApi.analyzeAsync).not.toHaveBeenCalled();
  });

  it('accepts HK suffix codes from autocomplete without local validation errors', async () => {
    vi.mocked(analysisApi.analyzeAsync).mockResolvedValue({
      taskId: 'task-hk-1',
      stockCode: '00700.HK',
      status: 'pending',
      message: 'accepted',
    } as never);

    await useStockPoolStore.getState().submitAnalysis({
      stockCode: '00700.HK',
      stockName: '腾讯控股',
      originalQuery: '00700',
      selectionSource: 'autocomplete',
    });

    const state = useStockPoolStore.getState();
    expect(state.inputError).toBeUndefined();
    expect(state.isAnalyzing).toBe(false);
    expect(analysisApi.analyzeAsync).toHaveBeenCalledWith(expect.objectContaining({
      stockCode: '00700.HK',
      reportType: 'detailed',
      stockName: '腾讯控股',
      originalQuery: '00700',
      selectionSource: 'autocomplete',
      notify: true,
    }));
  });

  it('merges newly discovered history items during silent refresh', async () => {
    // issue #176：静默刷新在第一页状态（无翻页链）改为整页替换快照，
    // 不再按旧快照拼接（旧快照拼接待翻页删除/写入会产生重复与串位）。
    useStockPoolStore.setState({
      historyItems: [historyItem],
      currentPage: 1,
      hasMore: true,
      historyNextCursor: null,
    });

    vi.mocked(historyApi.getList).mockResolvedValue({
      total: 2,
      page: 1,
      limit: 20,
      items: [
        { ...historyItem, id: 2, queryId: 'q-2', stockCode: 'AAPL', stockName: 'Apple' },
        historyItem,
      ],
      watermark: 2,
      nextCursor: null,
    });

    await useStockPoolStore.getState().refreshHistory(true);

    const state = useStockPoolStore.getState();
    expect(state.historyItems.map((item) => item.id)).toEqual([2, 1]);
    expect(state.currentPage).toBe(1);
  });

  it('skips routine silent refresh only after the paging chain actually started', async () => {
    // issue #176：只有用户真正翻页（pagesLoaded>1）才锁定快照；
    // 第一页状态（即使整页带出游标）静默刷新照常替换，新报告可见。
    vi.mocked(historyApi.getList).mockResolvedValue({
      total: 1,
      page: 1,
      limit: 20,
      items: [{ ...historyItem, id: 9, queryId: 'q-9' }],
      watermark: 9,
      nextCursor: null,
    });

    useStockPoolStore.setState({
      historyItems: [historyItem],
      currentPage: 2,
      historyNextCursor: 'cursor-page-3',
      hasMore: true,
    });

    await useStockPoolStore.getState().refreshHistory(true);

    expect(historyApi.getList).not.toHaveBeenCalled();
    expect(useStockPoolStore.getState().historyItems.map((item) => item.id)).toEqual([1]);

    // 显式对账（删除等）：即使链进行中也重开第一页。
    vi.mocked(historyApi.deleteRecords).mockResolvedValue({ deleted: 1 });
    useStockPoolStore.setState({ selectedHistoryIds: [1] });
    await useStockPoolStore.getState().deleteSelectedHistory();

    expect(historyApi.getList).toHaveBeenCalledTimes(1);
    expect(useStockPoolStore.getState().currentPage).toBe(1);
    expect(useStockPoolStore.getState().historyItems.map((item) => item.id)).toEqual([9]);
  });

  it('replaces page one via routine silent refresh while the user has not paged yet', async () => {
    useStockPoolStore.setState({
      historyItems: [historyItem],
      currentPage: 1,
      historyNextCursor: 'cursor-page-2',
      hasMore: true,
    });

    vi.mocked(historyApi.getList).mockResolvedValue({
      total: 3,
      page: 1,
      limit: 20,
      items: [
        { ...historyItem, id: 5, queryId: 'q-5' },
        historyItem,
      ],
      watermark: 5,
      nextCursor: 'cursor-page-2-new',
    });

    await useStockPoolStore.getState().refreshHistory(true);

    const state = useStockPoolStore.getState();
    expect(state.historyItems.map((item) => item.id)).toEqual([5, 1]);
    expect(state.currentPage).toBe(1);
    expect(state.historyNextCursor).toBe('cursor-page-2-new');
    expect(state.hasMore).toBe(true);
  });

  it('clears the stale visible report when its latest detail truly 404s', async () => {
    // R1：SPA 热回退到已删除深链——详情真实 404 时，同一条记录的旧正文
    // 不得残留（保持与地址一致的明确不可用状态）。
    useStockPoolStore.setState({
      selectedReport: {
        ...historyReport,
        meta: { ...historyReport.meta, id: 3, queryId: 'q-3' },
      },
    });
    vi.mocked(historyApi.getDetail).mockRejectedValue({
      response: { status: 404, data: { detail: { message: '历史记录不存在' } } },
    });

    await useStockPoolStore.getState().selectHistoryItem(3);

    const state = useStockPoolStore.getState();
    expect(state.selectedReport).toBeNull();
    expect(state.error).not.toBeNull();
  });

  it('does not launch the delete fallback over an admitted pending user selection', async () => {
    // R2 最终补审：用户已准入但详情在途的 #1 选择，不得被批量删除顺延
    // 的 #2 覆盖（请求世代会让后发起者胜出）——顺延让位给在途选择。
    const itemA = { ...historyItem, id: 3, queryId: 'q-3' };
    useStockPoolStore.setState({
      historyItems: [itemA],
      selectedHistoryIds: [3],
      selectedReport: {
        ...historyReport,
        meta: { ...historyReport.meta, id: 3, queryId: 'q-3' },
      },
    });

    let releaseDelete: (value: { deleted: number }) => void = () => {};
    const deletePromise = new Promise<{ deleted: number }>((resolve) => {
      releaseDelete = resolve;
    });
    vi.mocked(historyApi.deleteRecords).mockReturnValueOnce(deletePromise);

    let releaseUserDetail: (value: unknown) => void = () => {};
    const userDetailPromise = new Promise((resolve) => {
      releaseUserDetail = resolve;
    });
    // 按调用序路由（不用 once 队列：vi.clearAllMocks 不清 once 实现，
    // 未消费项会泄漏进后续测试）。
    const detailCalls: number[] = [];
    vi.mocked(historyApi.getDetail).mockImplementation((recordId: number) => {
      detailCalls.push(recordId);
      if (recordId === 1) {
        return userDetailPromise as never;
      }
      return Promise.reject(new Error('删除顺延不得发起第二次详情请求'));
    });
    vi.mocked(historyApi.getList).mockResolvedValue({
      total: 1,
      page: 1,
      limit: 20,
      items: [{ ...historyItem, id: 2, queryId: 'q-2' }],
      watermark: 2,
      nextCursor: null,
    });

    const deletion = useStockPoolStore.getState().deleteSelectedHistory();
    const userSelection = useStockPoolStore.getState().selectHistoryItem(1);
    releaseDelete({ deleted: 1 });
    await deletion;

    releaseUserDetail({
      ...historyReport,
      meta: { ...historyReport.meta, id: 1, queryId: 'q-1' },
      summary: { ...historyReport.summary, analysisSummary: '用户准入的#1' },
    });
    await userSelection;

    const state = useStockPoolStore.getState();
    expect(detailCalls).toEqual([1]);
    expect(state.selectedReport?.meta.id).toBe(1);
    expect(state.selectedReport?.summary.analysisSummary).toBe('用户准入的#1');
  });

  it('does not wipe a mid-flight newer selection when batch delete resolves', async () => {
    // R2 补审：删除在途时用户切换到的新报告，不得被入口捕获的旧选择误清。
    const itemA = { ...historyItem, id: 3, queryId: 'q-3' };
    useStockPoolStore.setState({
      historyItems: [itemA],
      selectedHistoryIds: [3],
      selectedReport: {
        ...historyReport,
        meta: { ...historyReport.meta, id: 3, queryId: 'q-3' },
      },
    });

    let releaseDelete: (value: { deleted: number }) => void = () => {};
    const deletePromise = new Promise<{ deleted: number }>((resolve) => {
      releaseDelete = resolve;
    });
    vi.mocked(historyApi.deleteRecords).mockReturnValueOnce(deletePromise);
    vi.mocked(historyApi.getDetail).mockResolvedValue({
      ...historyReport,
      meta: { ...historyReport.meta, id: 1, queryId: 'q-1' },
      summary: { ...historyReport.summary, analysisSummary: '新选的报告' },
    });
    vi.mocked(historyApi.getList).mockResolvedValue({
      total: 0,
      page: 1,
      limit: 20,
      items: [],
      watermark: 0,
      nextCursor: null,
    });

    const deletion = useStockPoolStore.getState().deleteSelectedHistory();
    await useStockPoolStore.getState().selectHistoryItem(1);
    expect(useStockPoolStore.getState().selectedReport?.meta.id).toBe(1);

    releaseDelete({ deleted: 1 });
    await deletion;

    const state = useStockPoolStore.getState();
    expect(state.selectedReport?.meta.id).toBe(1);
    expect(vi.mocked(historyApi.getDetail)).toHaveBeenLastCalledWith(1);
  });

  it('does not wipe a newer chosen report when an older selection 404s late', async () => {
    // R1：旧选择请求的迟到失败不得抹掉更新一次的成功选择。
    const deferredOld = createDeferred<unknown>();
    vi.mocked(historyApi.getDetail)
      .mockImplementationOnce(() => deferredOld.promise as never)
      .mockResolvedValueOnce({
        ...historyReport,
        meta: { ...historyReport.meta, id: 5, queryId: 'q-5' },
      } as never);

    const oldRequest = useStockPoolStore.getState().selectHistoryItem(3);
    const newerRequest = useStockPoolStore.getState().selectHistoryItem(5);
    await newerRequest;
    deferredOld.reject({
      response: { status: 404, data: { detail: { message: '历史记录不存在' } } },
    });
    await oldRequest;

    const state = useStockPoolStore.getState();
    expect(state.selectedReport?.meta.id).toBe(5);
  });

  it('does not drop an in-flight first continuation during routine silent refresh', async () => {
    // issue #176 R1：load-more 在途时，例行静默刷新不得用请求序号把
    // 在途下一页作废。
    useStockPoolStore.setState({
      historyItems: [historyItem],
      currentPage: 1,
      historyNextCursor: 'cursor-page-2',
      hasMore: true,
      isLoadingMore: true,
    });

    await useStockPoolStore.getState().refreshHistory(true);

    expect(historyApi.getList).not.toHaveBeenCalled();
    expect(useStockPoolStore.getState().isLoadingMore).toBe(true);
    expect(useStockPoolStore.getState().historyNextCursor).toBe('cursor-page-2');
  });

  it('pins snapshot chain so new reports do not leak into loaded pages', async () => {
    // issue #176：loadMore 以游标续页；翻页期间新写入不进入旧页链。
    const pageOneItem = { ...historyItem };
    const pageTwoItem = { ...historyItem, id: 2, queryId: 'q-2' };

    vi.mocked(historyApi.getList)
      .mockResolvedValueOnce({
        total: 2,
        page: 1,
        limit: 20,
        items: [pageOneItem],
        watermark: 9,
        nextCursor: 'cursor-page-2',
      })
      .mockResolvedValueOnce({
        total: 2,
        page: 1,
        limit: 20,
        items: [pageTwoItem],
        watermark: 9,
        nextCursor: null,
      });

    await useStockPoolStore.getState().loadInitialHistory();
    // 首页第一页走快照：normal_only、无日期窗口、无游标。
    expect(historyApi.getList).toHaveBeenLastCalledWith({
      normalOnly: true,
      limit: 20,
    });
    expect(useStockPoolStore.getState().historyNextCursor).toBe('cursor-page-2');
    expect(useStockPoolStore.getState().hasMore).toBe(true);

    await useStockPoolStore.getState().loadMoreHistory();

    expect(historyApi.getList).toHaveBeenLastCalledWith({
      normalOnly: true,
      limit: 20,
      cursor: 'cursor-page-2',
    });
    const state = useStockPoolStore.getState();
    expect(state.historyItems.map((item) => item.id)).toEqual([1, 2]);
    expect(state.historyNextCursor).toBeNull();
    expect(state.hasMore).toBe(false);
  });

  it('does not call the API when the snapshot chain is exhausted', async () => {
    useStockPoolStore.setState({ historyNextCursor: null, hasMore: false });

    await useStockPoolStore.getState().loadMoreHistory();

    expect(historyApi.getList).not.toHaveBeenCalled();
  });

  it('restarts page one without cursor when the snapshot expires mid-chain', async () => {
    const refreshedItems = [{ ...historyItem, id: 7, queryId: 'q-7' }];

    useStockPoolStore.setState({
      historyItems: [historyItem],
      currentPage: 2,
      historyNextCursor: 'stale-cursor',
      hasMore: true,
      historyReportDay: null,
    });

    vi.mocked(historyApi.getList)
      .mockResolvedValueOnce({
        total: 0,
        page: 1,
        limit: 20,
        items: [],
        snapshotExpired: true,
      })
      .mockResolvedValueOnce({
        total: 1,
        page: 1,
        limit: 20,
        items: refreshedItems,
        watermark: 7,
        nextCursor: null,
      });

    await useStockPoolStore.getState().loadMoreHistory();

    expect(historyApi.getList).toHaveBeenNthCalledWith(1, {
      normalOnly: true,
      limit: 20,
      cursor: 'stale-cursor',
    });
    expect(historyApi.getList).toHaveBeenNthCalledWith(2, {
      normalOnly: true,
      limit: 20,
    });

    const state = useStockPoolStore.getState();
    expect(state.historyItems.map((item) => item.id)).toEqual([7]);
    // 过期反馈保持可见（不在同一次自动重开中被复位）。
    expect(state.historySnapshotExpired).toBe(true);
    expect(state.historyNextCursor).toBeNull();
    expect(state.currentPage).toBe(1);
    expect(state.error).toBeNull();

    // 显式筛选变更复位反馈。
    vi.mocked(historyApi.getList).mockResolvedValue({
      total: 0,
      page: 1,
      limit: 20,
      items: [],
      watermark: 0,
      nextCursor: null,
    });
    await useStockPoolStore.getState().setHistoryReportDay(null);
    expect(useStockPoolStore.getState().historySnapshotExpired).toBe(false);
  });

  it('does not claim success when the expiry reopen fails', async () => {
    // issue #176 R1：过期后的第一页重开收到 503 时，不得显示
    // “已自动刷新到最新”；走既有 error 态并允许定时刷新重试。
    useStockPoolStore.setState({
      historyItems: [historyItem],
      currentPage: 2,
      historyNextCursor: 'stale-cursor',
      hasMore: true,
    });

    vi.mocked(historyApi.getList)
      .mockResolvedValueOnce({
        total: 0,
        page: 1,
        limit: 20,
        items: [],
        snapshotExpired: true,
      })
      .mockRejectedValueOnce({
        response: { status: 503, data: { detail: { message: '服务暂不可用' } } },
      });

    await useStockPoolStore.getState().loadMoreHistory();

    const state = useStockPoolStore.getState();
    expect(state.historySnapshotExpired).toBe(false);
    expect(state.error).not.toBeNull();
    // 页链已断开回到第一页状态：定时静默刷新可以重试。
    expect(state.currentPage).toBe(1);
    expect(state.historyNextCursor).toBeNull();

    vi.mocked(historyApi.getList).mockResolvedValue({
      total: 1,
      page: 1,
      limit: 20,
      items: [{ ...historyItem, id: 8, queryId: 'q-8' }],
      watermark: 8,
      nextCursor: null,
    });
    await useStockPoolStore.getState().refreshHistory(true);
    const retried = useStockPoolStore.getState();
    expect(retried.historyItems.map((item) => item.id)).toEqual([8]);
    // 错误的清除沿用既有 clearError 契约；此处只断言不虚报过期成功。
    expect(retried.historySnapshotExpired).toBe(false);
  });

  it('refetches page one with the selected report day filter and clears it', async () => {
    const dayItem = { ...historyItem, id: 3, queryId: 'q-3' };
    vi.mocked(historyApi.getList)
      .mockResolvedValueOnce({
        total: 1,
        page: 1,
        limit: 20,
        items: [dayItem],
        watermark: 3,
        nextCursor: null,
      })
      .mockResolvedValueOnce({
        total: 2,
        page: 1,
        limit: 20,
        items: [historyItem, dayItem],
        watermark: 3,
        nextCursor: null,
      });

    await useStockPoolStore.getState().setHistoryReportDay('2026-12-15');

    expect(historyApi.getList).toHaveBeenLastCalledWith({
      normalOnly: true,
      reportDay: '2026-12-15',
      limit: 20,
    });
    expect(useStockPoolStore.getState().historyReportDay).toBe('2026-12-15');

    await useStockPoolStore.getState().setHistoryReportDay(null);

    expect(historyApi.getList).toHaveBeenLastCalledWith({
      normalOnly: true,
      limit: 20,
    });
    expect(useStockPoolStore.getState().historyReportDay).toBeNull();
  });

  it('clears old day-scoped history synchronously on date change and keeps failure from resurfacing old rows', async () => {
    // issue #176 R2：切到 18th 失败后，旧 17th 的行/选中/页链不得继续以
    // 18th 名义暴露；迟到的旧日期请求按世代守卫丢弃；选中报告详情按
    // 契约独立保留。
    const deferred17 = createDeferred<HistoryListResponse>();
    useStockPoolStore.setState({
      historyItems: [{ ...historyItem, id: 11, queryId: 'q-11' }],
      selectedHistoryIds: [11],
      selectedReport: historyReport,
      currentPage: 2,
      historyNextCursor: 'cursor-17th',
      hasMore: true,
      historyReportDay: '2026-12-17',
    });

    vi.mocked(historyApi.getList)
      .mockImplementationOnce(() => deferred17.promise)
      .mockRejectedValueOnce({
        response: { status: 503, data: { detail: { message: '服务暂不可用' } } },
      });

    const loadMore17 = useStockPoolStore.getState().loadMoreHistory();
    // 日期切换在发起新请求前同步清空旧日期作用域状态。
    const dayChange = useStockPoolStore
      .getState()
      .setHistoryReportDay('2026-12-18');
    const cleared = useStockPoolStore.getState();
    expect(cleared.historyItems).toEqual([]);
    expect(cleared.selectedHistoryIds).toEqual([]);
    expect(cleared.historyNextCursor).toBeNull();
    expect(cleared.hasMore).toBe(false);
    expect(cleared.currentPage).toBe(1);
    // 选中报告详情独立于列表筛选，不随清空丢失。
    expect(cleared.selectedReport?.meta.id).toBe(1);

    // 迟到的旧 17th 续页响应按世代守卫丢弃，不回写旧行。
    deferred17.resolve({
      total: 3,
      page: 2,
      limit: 20,
      items: [{ ...historyItem, id: 12, queryId: 'q-12' }],
      watermark: 12,
      nextCursor: null,
    });
    await loadMore17;
    expect(useStockPoolStore.getState().historyItems).toEqual([]);

    // 18th 请求失败：真实失败态保留（error），旧数据不回显。
    await dayChange;
    const failed = useStockPoolStore.getState();
    expect(failed.error).not.toBeNull();
    expect(failed.historyItems).toEqual([]);
    expect(failed.selectedHistoryIds).toEqual([]);
    expect(failed.historyNextCursor).toBeNull();
    expect(failed.hasMore).toBe(false);
  });

  it('suppresses auto-select-first when the initial load opts out', async () => {
    // issue #176：深链打开 ?report=<id> 时，初始列表不得自动选首项遮盖深链错误。
    vi.mocked(historyApi.getList).mockResolvedValue({
      total: 1,
      page: 1,
      limit: 20,
      items: [historyItem],
      watermark: 1,
      nextCursor: null,
    });

    await useStockPoolStore.getState().loadInitialHistory({ autoSelectFirst: false });

    expect(historyApi.getDetail).not.toHaveBeenCalled();
    expect(useStockPoolStore.getState().selectedReport).toBeNull();
  });

  it('ignores late history responses after dashboard reset', async () => {
    const deferred = createDeferred<{
      total: number;
      page: number;
      limit: number;
      items: typeof historyItem[];
    }>();

    vi.mocked(historyApi.getList).mockImplementation(() => deferred.promise);

    const loadPromise = useStockPoolStore.getState().loadInitialHistory();
    useStockPoolStore.getState().resetDashboardState();

    deferred.resolve({
      total: 1,
      page: 1,
      limit: 20,
      items: [historyItem],
    });

    await loadPromise;

    const state = useStockPoolStore.getState();
    expect(state.historyItems).toHaveLength(0);
    expect(state.isLoadingHistory).toBe(false);
    expect(state.currentPage).toBe(1);
  });

  it('tracks task lifecycle updates and resets all dashboard state', () => {
    const pendingTask = {
      taskId: 'task-1',
      stockCode: '600519',
      stockName: '贵州茅台',
      status: 'pending' as const,
      progress: 0,
      reportType: 'detailed',
      createdAt: '2026-03-18T08:00:00Z',
    };

    useStockPoolStore.getState().syncTaskCreated(pendingTask);
    useStockPoolStore.getState().syncTaskUpdated({
      ...pendingTask,
      status: 'processing',
      progress: 60,
    });

    let state = useStockPoolStore.getState();
    expect(state.activeTasks).toHaveLength(1);
    expect(state.activeTasks[0].status).toBe('processing');

    useStockPoolStore.getState().removeTask('task-1');
    state = useStockPoolStore.getState();
    expect(state.activeTasks).toHaveLength(0);

    useStockPoolStore.setState({
      query: 'AAPL',
      selectedHistoryIds: [1],
      selectedReport: historyReport,
      markdownDrawerOpen: true,
      activeTasks: [
        {
          ...pendingTask,
          taskId: 'task-2',
          status: 'processing',
          progress: 80,
        },
      ],
    });

    useStockPoolStore.getState().resetDashboardState();
    state = useStockPoolStore.getState();
    expect(state.activeTasks).toHaveLength(0);
    expect(state.query).toBe('');
    expect(state.selectedHistoryIds).toHaveLength(0);
    expect(state.selectedReport).toBeNull();
    expect(state.markdownDrawerOpen).toBe(false);
  });

  it('ignores late task updates after a task has been removed', () => {
    const pendingTask = {
      taskId: 'task-1',
      stockCode: '600519',
      stockName: '贵州茅台',
      status: 'pending' as const,
      progress: 0,
      reportType: 'detailed',
      createdAt: '2026-03-18T08:00:00Z',
    };

    useStockPoolStore.getState().syncTaskCreated(pendingTask);
    useStockPoolStore.getState().removeTask('task-1');
    useStockPoolStore.getState().syncTaskUpdated({
      ...pendingTask,
      status: 'processing',
      progress: 35,
    });
    useStockPoolStore.getState().syncTaskCreated(pendingTask);

    expect(useStockPoolStore.getState().activeTasks).toHaveLength(0);
  });

  it('ignores unknown task updates after dashboard reset', () => {
    const pendingTask = {
      taskId: 'task-1',
      stockCode: '600519',
      stockName: '贵州茅台',
      status: 'pending' as const,
      progress: 0,
      reportType: 'detailed',
      createdAt: '2026-03-18T08:00:00Z',
    };

    useStockPoolStore.getState().syncTaskCreated(pendingTask);
    useStockPoolStore.getState().resetDashboardState();
    useStockPoolStore.getState().syncTaskUpdated({
      ...pendingTask,
      status: 'processing',
      progress: 35,
    });

    const state = useStockPoolStore.getState();
    expect(state.activeTasks).toHaveLength(0);
  });

  it('does not backfill unknown failed tasks from SSE updates', () => {
    useStockPoolStore.getState().syncTaskFailed({
      taskId: 'task-404',
      stockCode: 'AAPL',
      stockName: 'Apple',
      status: 'failed',
      progress: 100,
      reportType: 'detailed',
      createdAt: '2026-03-18T08:00:00Z',
      error: '分析失败',
    });

    const state = useStockPoolStore.getState();
    expect(state.activeTasks).toHaveLength(0);
    expect(state.error).toBeTruthy();
  });

  it('reconciles active tasks from a complete empty backend snapshot without dismissing them', async () => {
    const staleTask = createTask();
    useStockPoolStore.getState().syncTaskCreated(staleTask);
    vi.mocked(analysisApi.getTasks).mockResolvedValue(createTaskListResponse([]));

    await useStockPoolStore.getState().refreshActiveTasks();

    expect(analysisApi.getTasks).toHaveBeenCalledWith({
      status: 'pending,processing,cancel_requested',
      limit: 100,
    });
    expect(useStockPoolStore.getState().activeTasks).toHaveLength(0);

    useStockPoolStore.getState().syncTaskCreated(staleTask);
    expect(useStockPoolStore.getState().activeTasks).toEqual([staleTask]);
  });

  it('does not prune tasks created after an active-task refresh request started', async () => {
    const emptySnapshot = createDeferred<TaskListResponse>();
    const createdTask = createTask({
      taskId: 'task-created-after-request',
      status: 'pending',
      progress: 0,
    });
    const updatedTask = {
      ...createdTask,
      status: 'processing' as const,
      progress: 35,
    };
    vi.mocked(analysisApi.getTasks).mockReturnValue(emptySnapshot.promise);

    const refreshPromise = useStockPoolStore.getState().refreshActiveTasks();
    useStockPoolStore.getState().syncTaskCreated(createdTask);

    emptySnapshot.resolve(createTaskListResponse([]));
    await refreshPromise;

    expect(useStockPoolStore.getState().activeTasks).toEqual([createdTask]);

    useStockPoolStore.getState().syncTaskUpdated(updatedTask);
    expect(useStockPoolStore.getState().activeTasks).toEqual([updatedTask]);
  });

  it('upserts pending and processing tasks from the backend snapshot', async () => {
    const existingTask = createTask({ taskId: 'task-existing', progress: 30 });
    const updatedTask = createTask({ taskId: 'task-existing', progress: 80, message: 'LLM 正在生成分析结果' });
    const newTask = createTask({
      taskId: 'task-new',
      stockCode: '000001',
      stockName: '平安银行',
      status: 'pending',
      progress: 0,
    });
    useStockPoolStore.getState().syncTaskCreated(existingTask);
    vi.mocked(analysisApi.getTasks).mockResolvedValue(
      createTaskListResponse([updatedTask, newTask]),
    );

    await useStockPoolStore.getState().refreshActiveTasks();

    expect(useStockPoolStore.getState().activeTasks).toEqual([updatedTask, newTask]);
  });

  it('does not re-add dismissed tasks from backend reconciliation', async () => {
    const dismissedTask = createTask();
    useStockPoolStore.getState().syncTaskCreated(dismissedTask);
    useStockPoolStore.getState().removeTask(dismissedTask.taskId);
    vi.mocked(analysisApi.getTasks).mockResolvedValue(
      createTaskListResponse([dismissedTask]),
    );

    await useStockPoolStore.getState().refreshActiveTasks();

    expect(useStockPoolStore.getState().activeTasks).toHaveLength(0);
  });

  it('ignores late active-task snapshots from older refreshes', async () => {
    const staleSnapshot = createDeferred<TaskListResponse>();
    const freshSnapshot = createDeferred<TaskListResponse>();
    const staleTask = createTask({ taskId: 'task-stale' });
    const freshTask = createTask({ taskId: 'task-fresh', stockCode: '000001', stockName: '平安银行' });
    vi.mocked(analysisApi.getTasks)
      .mockReturnValueOnce(staleSnapshot.promise)
      .mockReturnValueOnce(freshSnapshot.promise);

    const staleRefresh = useStockPoolStore.getState().refreshActiveTasks();
    const freshRefresh = useStockPoolStore.getState().refreshActiveTasks();

    freshSnapshot.resolve(createTaskListResponse([freshTask]));
    await freshRefresh;
    expect(useStockPoolStore.getState().activeTasks).toEqual([freshTask]);

    staleSnapshot.resolve(createTaskListResponse([staleTask]));
    await staleRefresh;
    expect(useStockPoolStore.getState().activeTasks).toEqual([freshTask]);
  });

  it('does not prune local tasks when the backend active-task snapshot is incomplete', async () => {
    const localTask = createTask({ taskId: 'task-local' });
    const remoteTask = createTask({ taskId: 'task-remote', stockCode: '000001', stockName: '平安银行' });
    useStockPoolStore.getState().syncTaskCreated(localTask);
    vi.mocked(analysisApi.getTasks).mockResolvedValue(
      createTaskListResponse([remoteTask], { processing: 2, total: 2 }),
    );

    await useStockPoolStore.getState().refreshActiveTasks();

    expect(useStockPoolStore.getState().activeTasks).toEqual([localTask, remoteTask]);
  });

  it('prunes stale local tasks when a complete backend snapshot contains cancel-requested tasks', async () => {
    const staleTask = createTask({ taskId: 'task-stale', status: 'processing' });
    const cancelRequestedTask = createTask({
      taskId: 'task-cancel-requested',
      status: 'cancel_requested',
      progress: 60,
      message: '正在取消任务',
    });
    useStockPoolStore.getState().syncTaskCreated(staleTask);
    vi.mocked(analysisApi.getTasks).mockResolvedValue(
      createTaskListResponse([cancelRequestedTask]),
    );

    await useStockPoolStore.getState().refreshActiveTasks();

    expect(useStockPoolStore.getState().activeTasks).toEqual([cancelRequestedTask]);
  });

  it('keeps active tasks unchanged when backend reconciliation fails', async () => {
    const activeTask = createTask();
    useStockPoolStore.getState().syncTaskCreated(activeTask);
    vi.mocked(analysisApi.getTasks).mockRejectedValue(new Error('network failed'));

    await useStockPoolStore.getState().refreshActiveTasks();

    expect(useStockPoolStore.getState().activeTasks).toEqual([activeTask]);
  });

  it('triggers an analysis with the forceRefresh flag', async () => {
    vi.mocked(analysisApi.analyzeAsync).mockResolvedValue({
      taskId: 'task-force-1',
      status: 'pending',
    } as never);

    await useStockPoolStore.getState().submitAnalysis({
      stockCode: '600519',
      forceRefresh: true,
    });

    expect(analysisApi.analyzeAsync).toHaveBeenCalledWith(expect.objectContaining({
      stockCode: '600519',
      forceRefresh: true,
    }));
  });
});
