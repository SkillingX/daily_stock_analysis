import { StrictMode } from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { analysisApi, DuplicateTaskError } from '../../api/analysis';
import { agentApi } from '../../api/agent';
import { historyApi } from '../../api/history';
import { systemConfigApi } from '../../api/systemConfig';
import { UiLanguageProvider } from '../../contexts/UiLanguageContext';
import { useStockPoolStore } from '../../stores';
import type { RunFlowSnapshot } from '../../types/runFlow';
import { getReportText, normalizeReportLanguage } from '../../utils/reportLanguage';
import { UI_LANGUAGE_STORAGE_KEY } from '../../utils/uiLanguage';
import HomePage from '../HomePage';

const navigateMock = vi.fn();

vi.mock('react-router-dom', async () => {
  const actual = await vi.importActual<typeof import('react-router-dom')>('react-router-dom');
  return {
    ...actual,
    useNavigate: () => navigateMock,
  };
});

vi.mock('../../api/history', () => ({
  historyApi: {
    getList: vi.fn(),
    getDetail: vi.fn(),
    getNews: vi.fn().mockResolvedValue({ total: 0, items: [] }),
    getMarkdown: vi.fn().mockResolvedValue('# report'),
    getDiagnostics: vi.fn(),
    getRecordFlow: vi.fn(),
    getStockBarList: vi.fn().mockResolvedValue({ total: 0, items: [] }),
    deleteByCode: vi.fn(),
    deleteRecords: vi.fn(),
  },
}));

vi.mock('../../api/analysis', async () => {
  const actual = await vi.importActual<typeof import('../../api/analysis')>('../../api/analysis');
  return {
    ...actual,
    analysisApi: {
      analyzeAsync: vi.fn(),
      triggerMarketReview: vi.fn(),
      getStatus: vi.fn(),
      getTasks: vi.fn(),
      getTaskFlow: vi.fn(),
    },
  };
});

vi.mock('../../api/systemConfig', () => ({
  systemConfigApi: {
    getSetupStatus: vi.fn(),
    getWatchlist: vi.fn().mockResolvedValue([]),
  },
}));

vi.mock('../../api/agent', () => ({
  agentApi: {
    getSkills: vi.fn(),
  },
}));

vi.mock('../../hooks/useTaskStream', () => ({
  useTaskStream: vi.fn(),
}));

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
    reportLanguage: 'zh' as const,
    createdAt: '2026-03-18T08:00:00Z',
  },
  summary: {
    analysisSummary: '趋势维持强势',
    operationAdvice: '继续观察买点',
    trendPrediction: '短线震荡偏强',
    sentimentScore: 78,
  },
};

const marketReviewHistoryItem = {
  id: 2,
  queryId: 'market-review-q-1',
  stockCode: 'MARKET',
  stockName: '大盘复盘',
  reportType: 'market_review' as const,
  createdAt: '2026-03-18T08:00:00Z',
};

const marketReviewHistoryReport = {
  meta: {
    id: 2,
    queryId: 'market-review-q-1',
    stockCode: 'MARKET',
    stockName: '大盘复盘',
    reportType: 'market_review' as const,
    reportLanguage: 'zh' as const,
    createdAt: '2026-03-18T08:00:00Z',
  },
  summary: {
    analysisSummary: '大盘复盘摘要',
    operationAdvice: '查看复盘',
    trendPrediction: '大盘复盘',
    sentimentScore: 50,
  },
};

const runFlowSnapshot: RunFlowSnapshot = {
  taskId: 'task-1',
  traceId: 'trace-1',
  stockCode: '600519',
  stockName: '贵州茅台',
  status: 'running',
  generatedAt: '2026-06-08T08:00:00Z',
  summary: {
    elapsedMs: 1200,
    failedAttempts: 0,
    fallbackCount: 0,
    dataSourceCount: 1,
    eventCount: 1,
  },
  lanes: [
    { id: 'entry', label: '入口', order: 1 },
    { id: 'analysis', label: '分析引擎', order: 2 },
  ],
  nodes: [
    {
      id: 'request',
      lane: 'entry',
      kind: 'entry',
      label: '用户请求',
      status: 'success',
    },
    {
      id: 'analysis',
      lane: 'analysis',
      kind: 'analysis',
      label: '分析流程',
      status: 'running',
    },
  ],
  edges: [
    {
      id: 'request-analysis',
      from: 'request',
      to: 'analysis',
      kind: 'control',
      status: 'running',
      label: '调度',
    },
  ],
  events: [
    {
      id: 'evt-1',
      timestamp: '2026-06-08T08:00:00Z',
      severity: 'info',
      type: 'task_started',
      nodeId: 'analysis',
      title: '任务开始',
    },
  ],
};

describe('HomePage', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    navigateMock.mockReset();
    window.localStorage.clear();
    useStockPoolStore.getState().resetDashboardState();
    vi.mocked(analysisApi.getTasks).mockResolvedValue({
      total: 0,
      pending: 0,
      processing: 0,
      tasks: [],
    });
    vi.mocked(agentApi.getSkills).mockResolvedValue({ skills: [], default_skill_id: '' });
    vi.mocked(historyApi.getDiagnostics).mockResolvedValue({
      status: 'unknown',
      statusLabel: '未知',
      reason: '旧报告或诊断证据不足，无法判断本次运行状态',
      components: {},
      copyText: 'data_status: unknown',
    });
    vi.mocked(historyApi.getRecordFlow).mockResolvedValue(runFlowSnapshot);
    vi.mocked(analysisApi.getTaskFlow).mockResolvedValue(runFlowSnapshot);
    vi.mocked(systemConfigApi.getSetupStatus).mockResolvedValue({
      isComplete: true,
      readyForSmoke: true,
      requiredMissingKeys: [],
      nextStepKey: null,
      checks: [],
    });
  });

  it('renders the dashboard workspace and auto-loads the first report', async () => {
    vi.mocked(historyApi.getList).mockResolvedValue({
      total: 1,
      page: 1,
      limit: 20,
      items: [historyItem],
    });
    vi.mocked(historyApi.getDetail).mockResolvedValue(historyReport);
    vi.mocked(analysisApi.analyzeAsync).mockResolvedValue({
      taskId: 'task-1',
      status: 'pending',
    });

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    const dashboard = await screen.findByTestId('home-dashboard');
    expect(dashboard).toBeInTheDocument();
    expect(dashboard.className).toContain('h-[calc(100vh-5rem)]');
    expect(dashboard.className).toContain('lg:h-[calc(100vh-2rem)]');
    expect(dashboard.firstElementChild?.className).toContain('min-h-0');
    expect(dashboard.querySelector('.flex-1.flex.min-h-0.overflow-hidden')).toBeTruthy();
    expect(screen.getByTestId('home-dashboard-scroll')).toBeInTheDocument();
    expect(screen.getByPlaceholderText('输入股票代码或名称，如 600519、贵州茅台、AAPL')).toBeInTheDocument();
    expect(await screen.findByText('趋势维持强势')).toBeInTheDocument();
    expect(
      screen.getByRole('button', {
        name: getReportText(normalizeReportLanguage(historyReport.meta.reportLanguage)).fullReport,
      }),
    ).toBeInTheDocument();
    expect(historyApi.getMarkdown).not.toHaveBeenCalled();
  });

  it('loads markdown only after opening the full report drawer', async () => {
    vi.mocked(historyApi.getList).mockResolvedValue({
      total: 1,
      page: 1,
      limit: 20,
      items: [historyItem],
    });
    vi.mocked(historyApi.getDetail).mockResolvedValue(historyReport);
    vi.mocked(historyApi.getMarkdown).mockResolvedValue('# Full Markdown Report');

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    const fullReportButton = await screen.findByRole('button', {
      name: getReportText(normalizeReportLanguage(historyReport.meta.reportLanguage)).fullReport,
    });
    expect(historyApi.getMarkdown).not.toHaveBeenCalled();

    fireEvent.click(fullReportButton);

    await waitFor(() => {
      expect(historyApi.getMarkdown).toHaveBeenCalledWith(historyReport.meta.id);
    });
    expect(await screen.findByRole('heading', { name: 'Full Markdown Report' })).toBeInTheDocument();
  });

  it('shows the empty report workspace when history is empty', async () => {
    vi.mocked(historyApi.getList).mockResolvedValue({
      total: 0,
      page: 1,
      limit: 20,
      items: [],
    });

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    expect(await screen.findByText('开始分析')).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: '开始分析', level: 3 })).toBeInTheDocument();
    expect(screen.getByText('输入股票代码进行分析，或从左侧选择历史报告查看。')).toBeInTheDocument();
    expect(screen.getByText('暂无个股记录')).toBeInTheDocument();
  });

  it('opens the run-flow drawer from an active task in TaskPanel', async () => {
    vi.mocked(historyApi.getList).mockResolvedValue({
      total: 0,
      page: 1,
      limit: 20,
      items: [],
    });
    vi.mocked(analysisApi.getTasks).mockResolvedValue({
      total: 1,
      pending: 0,
      processing: 1,
      tasks: [
        {
          taskId: 'task-1',
          traceId: 'trace-1',
          stockCode: '600519',
          stockName: '贵州茅台',
          status: 'processing',
          progress: 35,
          message: '分析中',
          reportType: 'detailed',
          createdAt: '2026-06-08T08:00:00Z',
        },
      ],
    });

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    fireEvent.click(await screen.findByRole('button', { name: '查看 贵州茅台 运行流' }));

    await waitFor(() => {
      expect(analysisApi.getTaskFlow).toHaveBeenCalledWith('task-1');
    });
    expect(await screen.findByTestId('run-flow-panel')).toBeInTheDocument();
    expect(screen.getByText('贵州茅台 运行流')).toBeInTheDocument();
  });

  it('opens the run-flow drawer from completed report diagnostics', async () => {
    vi.mocked(historyApi.getList).mockResolvedValue({
      total: 1,
      page: 1,
      limit: 20,
      items: [historyItem],
    });
    vi.mocked(historyApi.getDetail).mockResolvedValue(historyReport);

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    fireEvent.click(await screen.findByText('运行状态'));
    fireEvent.click(screen.getByRole('button', { name: '查看历史记录 1 运行流' }));

    await waitFor(() => {
      expect(historyApi.getRecordFlow).toHaveBeenCalledWith(1);
    });
    expect(await screen.findByTestId('run-flow-panel')).toBeInTheDocument();
    expect(screen.getByText('贵州茅台 历史运行流')).toBeInTheDocument();
  });

  it('shows market review history in the stock bar', async () => {
    vi.mocked(historyApi.getStockBarList).mockResolvedValue({
      total: 1,
      items: [{
        id: 11,
        stockCode: 'AAPL',
        stockName: 'Apple',
        reportType: 'detailed',
        sentimentScore: 72,
        operationAdvice: '观察',
        analysisCount: 2,
        lastAnalysisTime: '2026-03-19T08:00:00Z',
      }],
    });
    vi.mocked(historyApi.getList).mockImplementation((params: { reportType?: string } = {}) => {
      if (params.reportType === 'market_review') {
        return Promise.resolve({
          total: 1,
          page: 1,
          limit: 10,
          items: [marketReviewHistoryItem],
        });
      }
      return Promise.resolve({
        total: 0,
        page: 1,
        limit: 20,
        items: [],
      });
    });
    vi.mocked(historyApi.getDetail).mockResolvedValue(marketReviewHistoryReport);

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    expect(await screen.findByRole('button', { name: /MARKET/ })).toBeInTheDocument();
    const newerStockButton = await screen.findByRole('button', { name: /AAPL/ });
    const marketButton = await screen.findByRole('button', { name: /MARKET/ });
    expect(newerStockButton.compareDocumentPosition(marketButton) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(screen.queryByText('大盘复盘历史')).not.toBeInTheDocument();
    expect(historyApi.getList).toHaveBeenCalledWith({
      stockCode: 'MARKET',
      reportType: 'market_review',
      page: 1,
      limit: 10,
    });

    fireEvent.click(await screen.findByRole('button', { name: /MARKET/ }));

    expect(await screen.findByText('大盘复盘摘要')).toBeInTheDocument();
  });

  it('removes the MARKET stock bar item after deleting market review history', async () => {
    let isMarketReviewDeleted = false;
    vi.mocked(historyApi.getStockBarList).mockResolvedValue({
      total: 0,
      items: [],
    });
    vi.mocked(historyApi.getList).mockImplementation((params: { reportType?: string } = {}) => {
      if (params.reportType === 'market_review') {
        return Promise.resolve({
          total: isMarketReviewDeleted ? 0 : 1,
          page: 1,
          limit: 10,
          items: isMarketReviewDeleted ? [] : [marketReviewHistoryItem],
        });
      }
      return Promise.resolve({
        total: 0,
        page: 1,
        limit: 20,
        items: [],
      });
    });
    vi.mocked(historyApi.deleteByCode).mockImplementation(async () => {
      isMarketReviewDeleted = true;
      return { deleted: 1 };
    });

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    expect(await screen.findByRole('button', { name: /MARKET/ })).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: '删除 大盘复盘 历史记录' }));

    await waitFor(() => {
      expect(screen.queryByRole('button', { name: /MARKET/ })).not.toBeInTheDocument();
    });
    expect(historyApi.deleteByCode).toHaveBeenCalledWith('MARKET');
  });

  it('surfaces duplicate task warnings from dashboard submission', async () => {
    vi.mocked(historyApi.getList).mockResolvedValue({
      total: 0,
      page: 1,
      limit: 20,
      items: [],
    });
    vi.mocked(analysisApi.analyzeAsync).mockRejectedValue(
      new DuplicateTaskError('600519', 'task-1', '股票 600519 正在分析中'),
    );

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    const input = await screen.findByPlaceholderText('输入股票代码或名称，如 600519、贵州茅台、AAPL');
    fireEvent.change(input, { target: { value: '600519' } });
    fireEvent.click(screen.getByRole('button', { name: '分析' }));

    await waitFor(() => {
      expect(screen.getByText(/股票 600519 正在分析中/)).toBeInTheDocument();
    });
    expect(screen.getByText(/股票 600519 正在分析中/).closest('[role="alert"]')).toBeInTheDocument();
  });

  it('submits market review from the home toolbar', async () => {
    vi.mocked(historyApi.getList).mockResolvedValue({
      total: 0,
      page: 1,
      limit: 20,
      items: [],
    });
    vi.mocked(analysisApi.triggerMarketReview).mockResolvedValue({
      status: 'accepted',
      sendNotification: true,
      message: '大盘复盘任务已提交',
      taskId: 'task-1',
    });
    vi.mocked(analysisApi.getStatus).mockResolvedValue({
      taskId: 'task-1',
      status: 'completed',
      marketReviewReport: '市场复盘报告示例文本',
    });

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    fireEvent.click(await screen.findByRole('button', { name: '大盘复盘' }));

    await waitFor(() => {
      expect(analysisApi.triggerMarketReview).toHaveBeenCalledWith({ sendNotification: true });
    });
    expect(await screen.findByText('大盘复盘已完成')).toBeInTheDocument();
    expect(await screen.findByText('市场复盘报告示例文本')).toBeInTheDocument();
    expect(analysisApi.getStatus).toHaveBeenCalledWith('task-1');
  });

  it('keeps report language unset when only the UI language is English', async () => {
    window.localStorage.setItem(UI_LANGUAGE_STORAGE_KEY, 'en');
    vi.mocked(historyApi.getList).mockResolvedValue({
      total: 0,
      page: 1,
      limit: 20,
      items: [],
    });
    vi.mocked(analysisApi.analyzeAsync).mockResolvedValue({
      taskId: 'task-1',
      status: 'pending',
    });
    vi.mocked(analysisApi.triggerMarketReview).mockResolvedValue({
      status: 'accepted',
      sendNotification: true,
      message: 'Market review task submitted',
      taskId: 'market-task-1',
    });
    vi.mocked(analysisApi.getStatus).mockResolvedValue({
      taskId: 'market-task-1',
      status: 'completed',
      marketReviewReport: 'Market review report',
      marketReviewPayload: {
        kind: 'market_review',
        language: 'en',
        title: 'Market review',
        sections: [],
      },
    });

    render(
      <UiLanguageProvider>
        <MemoryRouter>
          <HomePage />
        </MemoryRouter>
      </UiLanguageProvider>,
    );

    fireEvent.change(await screen.findByPlaceholderText('Enter a stock code or name, e.g. 600519, Kweichow Moutai, AAPL'), {
      target: { value: 'AAPL' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Analyze' }));
    fireEvent.click(screen.getByRole('button', { name: 'Market review' }));

    await waitFor(() => {
      expect(analysisApi.analyzeAsync).toHaveBeenCalled();
      expect(analysisApi.triggerMarketReview).toHaveBeenCalledWith({ sendNotification: true });
    });
    expect(vi.mocked(analysisApi.analyzeAsync).mock.calls[0]?.[0]).not.toHaveProperty('reportLanguage');
  });

  it('uses the payload language for live market review controls', async () => {
    vi.mocked(historyApi.getList).mockResolvedValue({
      total: 0,
      page: 1,
      limit: 20,
      items: [],
    });
    vi.mocked(analysisApi.triggerMarketReview).mockResolvedValue({
      status: 'accepted',
      sendNotification: true,
      message: 'Market review task submitted',
      taskId: 'task-1',
    });
    vi.mocked(analysisApi.getStatus).mockResolvedValue({
      taskId: 'task-1',
      status: 'completed',
      marketReviewReport: '# US Market Recap\n\n## Summary\n\nUS market review body',
      marketReviewPayload: {
        kind: 'market_review',
        region: 'us',
        language: 'en',
        title: 'US Market Recap',
        sections: [
          {
            key: 'summary',
            title: 'Summary',
            markdown: 'US market review body',
          },
        ],
      },
    });

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    fireEvent.click(await screen.findByRole('button', { name: '大盘复盘' }));

    expect(await screen.findByRole('button', { name: 'Copy Markdown Source' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Copy Plain Text' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '复制 Markdown 源码' })).not.toBeInTheDocument();
  });

  it('scrolls the dashboard to market review feedback after toolbar clicks', async () => {
    vi.mocked(historyApi.getList).mockResolvedValue({
      total: 1,
      page: 1,
      limit: 20,
      items: [historyItem],
    });
    vi.mocked(historyApi.getDetail).mockResolvedValue(historyReport);
    vi.mocked(analysisApi.triggerMarketReview).mockResolvedValue({
      status: 'accepted',
      sendNotification: true,
      message: '大盘复盘任务已提交',
      taskId: 'task-1',
    });
    vi.mocked(analysisApi.getStatus).mockResolvedValue({
      taskId: 'task-1',
      status: 'completed',
      marketReviewReport: '市场复盘报告示例文本',
    });

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    await screen.findByText('趋势维持强势');
    const dashboardScroll = screen.getByTestId('home-dashboard-scroll');
    const scrollToMock = vi.fn(function scrollTo(this: HTMLElement, options?: ScrollToOptions) {
      if (typeof options?.top === 'number') {
        this.scrollTop = options.top;
      }
    });
    Object.defineProperty(dashboardScroll, 'scrollTo', {
      configurable: true,
      value: scrollToMock,
    });
    dashboardScroll.scrollTop = 480;

    fireEvent.click(screen.getByRole('button', { name: '大盘复盘' }));

    await waitFor(() => {
      expect(scrollToMock).toHaveBeenCalledWith({ top: 0, behavior: 'smooth' });
    });
    expect(dashboardScroll.scrollTop).toBe(0);
    expect(await screen.findByText('大盘复盘已完成')).toBeInTheDocument();
  });

  it('keeps market review results in the main dashboard scroll area', async () => {
    vi.mocked(historyApi.getList).mockResolvedValue({
      total: 0,
      page: 1,
      limit: 20,
      items: [],
    });
    vi.mocked(analysisApi.triggerMarketReview).mockResolvedValue({
      status: 'accepted',
      sendNotification: true,
      message: '大盘复盘任务已提交',
      taskId: 'task-1',
    });
    vi.mocked(analysisApi.getStatus).mockResolvedValue({
      taskId: 'task-1',
      status: 'completed',
      marketReviewReport: [
        '# A股市场复盘',
        '',
        '> 市场情绪修复',
        '',
        '## 指数概览',
        '',
        '| 指数 | 表现 |',
        '| --- | --- |',
        '| 上证指数 | 震荡走强 |',
        '',
        '## 风险提示',
        '',
        '- 资金回流核心资产',
      ].join('\n'),
      marketReviewPayload: {
        kind: 'market_review',
        region: 'cn',
        title: 'A股市场复盘',
        breadth: {
          upCount: 3200,
          downCount: 1700,
          limitUpCount: 60,
          limitDownCount: 8,
          totalAmount: 9800,
          turnoverUnit: '亿',
        },
        indices: [
          {
            code: '000001',
            name: '上证指数',
            current: 3150.2,
            changePct: 0.62,
            high: 3168.4,
            low: 3120.8,
          },
        ],
        sections: [
          {
            key: 'index_overview',
            title: '指数概览',
            markdown: '| 指数 | 表现 |\n| --- | --- |\n| 上证指数 | 震荡走强 |',
          },
          {
            key: 'risk',
            title: '风险提示',
            markdown: '- 资金回流核心资产',
          },
        ],
      },
    });

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    fireEvent.click(await screen.findByRole('button', { name: '大盘复盘' }));

    const dashboardScroll = screen.getByTestId('home-dashboard-scroll');
    const marketReviewReport = await screen.findByTestId('market-review-report');
    expect(dashboardScroll).toContainElement(marketReviewReport);
    expect(marketReviewReport.className).not.toContain('max-h-64');
    expect(marketReviewReport.className).not.toContain('overflow-y-auto');
    expect(screen.getByRole('heading', { name: '结构化大盘数据' })).toBeInTheDocument();
    expect(screen.getByText('3200')).toBeInTheDocument();
    expect(screen.getByText('3150.2')).toBeInTheDocument();
    expect(marketReviewReport.querySelector('h2, h3')?.textContent).not.toBe('A股市场复盘');
    expect(screen.getByRole('heading', { name: '指数概览' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: '风险提示' })).toBeInTheDocument();
    expect(screen.getAllByRole('table').length).toBeGreaterThanOrEqual(2);
    expect(screen.queryByText('# A股市场复盘')).not.toBeInTheDocument();
    expect(screen.queryByText('开始分析')).not.toBeInTheDocument();
  });

  it('shows first-run setup gaps and links to settings', async () => {
    vi.mocked(historyApi.getList).mockResolvedValue({
      total: 0,
      page: 1,
      limit: 20,
      items: [],
    });
    vi.mocked(systemConfigApi.getSetupStatus).mockResolvedValue({
      isComplete: false,
      readyForSmoke: false,
      requiredMissingKeys: ['llm_primary', 'stock_list'],
      nextStepKey: 'llm_primary',
      checks: [
        {
          key: 'llm_primary',
          title: 'LLM 主渠道',
          category: 'ai_model',
          required: true,
          status: 'needs_action',
          message: '缺少主模型配置',
        },
        {
          key: 'stock_list',
          title: '自选股',
          category: 'base',
          required: true,
          status: 'needs_action',
          message: '缺少自选股',
        },
      ],
    });

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    expect(await screen.findByText('基础配置未完成')).toBeInTheDocument();
    expect(screen.getByText(/LLM 主渠道、自选股/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '去配置' }));
    expect(navigateMock).toHaveBeenCalledWith('/settings');
  });

  it('navigates to chat with report context when asking a follow-up question', async () => {
    vi.mocked(historyApi.getList).mockResolvedValue({
      total: 1,
      page: 1,
      limit: 20,
      items: [historyItem],
    });
    vi.mocked(historyApi.getDetail).mockResolvedValue(historyReport);

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    const followUpButton = await screen.findByRole('button', { name: '追问 AI' });
    fireEvent.click(followUpButton);

    expect(navigateMock).toHaveBeenCalledWith(
      '/chat?stock=600519&name=%E8%B4%B5%E5%B7%9E%E8%8C%85%E5%8F%B0&recordId=1',
    );
  });

  it('opens and closes the mobile history drawer without changing dashboard styles', async () => {
    vi.mocked(historyApi.getList).mockResolvedValue({
      total: 0,
      page: 1,
      limit: 20,
      items: [],
    });

    const { container } = render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    const trigger = await screen.findByRole('button', { name: '历史记录' });
    fireEvent.click(trigger);

    expect(container.querySelector('.page-drawer-overlay')).toBeTruthy();
    expect(container.querySelector('.dashboard-card')).toBeTruthy();

    fireEvent.click(container.querySelector('.fixed.inset-0.z-40') as HTMLElement);

    await waitFor(() => {
      expect(container.querySelector('.page-drawer-overlay')).toBeFalsy();
    });
  });

  it('keeps same-stock history range controls in empty result state and allows switching back', async () => {
    const staleReport = {
      ...historyReport,
      meta: {
        ...historyReport.meta,
        createdAt: '2020-01-01T08:00:00Z',
      },
    };

    vi.mocked(historyApi.getStockBarList).mockResolvedValue({
      total: 1,
      items: [
        {
          id: 1,
          stockCode: '600519',
          stockName: '贵州茅台',
          reportType: 'detailed',
          sentimentScore: 58,
          operationAdvice: '继续观察买点',
          analysisCount: 2,
          lastAnalysisTime: '2026-03-21T08:00:00Z',
        },
      ],
    });

    vi.mocked(historyApi.getList).mockImplementation((params: { stockCode?: string; startDate?: string } = {}) => {
      if (!Object.prototype.hasOwnProperty.call(params, 'stockCode')) {
        return Promise.resolve({
          total: 1,
          page: 1,
          limit: 20,
          items: [historyItem],
        });
      }

      return Promise.resolve({
        total: 0,
        page: 1,
        limit: 20,
        items: [],
      });
    });
    vi.mocked(historyApi.getDetail).mockResolvedValue(staleReport);

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    const historyTrendButton = await screen.findByRole('button', { name: '历史趋势' });
    fireEvent.click(historyTrendButton);

    const range30Button = await screen.findByRole('button', { name: '近30天' });
    fireEvent.click(range30Button);

    await waitFor(() => {
      expect(screen.getByText('暂无更多同股历史分析')).toBeInTheDocument();
      expect(screen.getByRole('button', { name: '全部历史' })).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole('button', { name: '全部历史' }));

    await waitFor(() => {
      expect(screen.queryByText('暂无更多同股历史分析')).not.toBeInTheDocument();
    });
    expect(screen.getAllByRole('button', { name: /贵州茅台/ }).length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText(/2次/)).toBeInTheDocument();

    const historyCalls = vi.mocked(historyApi.getList).mock.calls.filter((call) => call[0]?.stockCode === '600519');
    expect(historyCalls).toHaveLength(3);
    expect(historyCalls[1][0]).toHaveProperty('startDate');
    expect(historyCalls[2][0]).not.toHaveProperty('startDate');
  });

  it('renders active task panel content from dashboard state', async () => {
    const activeTask = {
      taskId: 'task-1',
      stockCode: '600519',
      stockName: '贵州茅台',
      status: 'processing' as const,
      progress: 45,
      message: '正在抓取最新行情',
      reportType: 'detailed',
      createdAt: '2026-03-18T08:00:00Z',
    };
    vi.mocked(historyApi.getList).mockResolvedValue({
      total: 0,
      page: 1,
      limit: 20,
      items: [],
    });
    vi.mocked(analysisApi.getTasks).mockResolvedValue({
      total: 1,
      pending: 0,
      processing: 1,
      tasks: [activeTask],
    });

    useStockPoolStore.setState({
      activeTasks: [activeTask],
    });

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    expect(await screen.findByText('分析任务')).toBeInTheDocument();
    expect(screen.getByText('正在抓取最新行情')).toBeInTheDocument();
  });

  it('triggers reanalyze for the current report even if the search input has other text', async () => {
    vi.mocked(historyApi.getList).mockResolvedValue({
      total: 1,
      page: 1,
      limit: 20,
      items: [historyItem],
    });
    vi.mocked(historyApi.getDetail).mockResolvedValue(historyReport);
    vi.mocked(analysisApi.analyzeAsync).mockResolvedValue({
      taskId: 'task-re-1',
      status: 'pending',
    });

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    // Wait for the report to load
    await screen.findByText('趋势维持强势');

    // Type something else in the search box
    const input = screen.getByPlaceholderText('输入股票代码或名称，如 600519、贵州茅台、AAPL');
    fireEvent.change(input, { target: { value: 'AAPL' } });

    // Click "Reanalyze"
    const reanalyzeButton = screen.getByRole('button', { name: '重新分析' });
    fireEvent.click(reanalyzeButton);

    // Verify that analyzeAsync is called with the report's stock code, not the search box text
    expect(analysisApi.analyzeAsync).toHaveBeenCalledWith(expect.objectContaining({
      stockCode: '600519',
      originalQuery: '600519',
      forceRefresh: true,
    }));
    expect(vi.mocked(analysisApi.analyzeAsync).mock.calls[0]?.[0]).not.toHaveProperty('reportLanguage');
  });

  it('passes the selected strategy when submitting stock analysis', async () => {
    vi.mocked(agentApi.getSkills).mockResolvedValue({
      default_skill_id: 'bull_trend',
      skills: [
        { id: 'bull_trend', name: '默认多头趋势', description: '趋势分析' },
        { id: 'growth_quality', name: '成长质量', description: '成长股分析' },
      ],
    });
    vi.mocked(historyApi.getList).mockResolvedValue({
      total: 0,
      page: 1,
      limit: 20,
      items: [],
    });
    vi.mocked(analysisApi.analyzeAsync).mockResolvedValue({
      taskId: 'task-strategy-1',
      status: 'pending',
    });

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    fireEvent.click(await screen.findByRole('button', { name: '策略' }));
    fireEvent.click(screen.getByRole('menuitemradio', { name: /成长质量/ }));

    const input = screen.getByPlaceholderText('输入股票代码或名称，如 600519、贵州茅台、AAPL');
    fireEvent.change(input, { target: { value: '600519' } });
    fireEvent.click(screen.getByRole('button', { name: '分析' }));

    await waitFor(() => {
      expect(analysisApi.analyzeAsync).toHaveBeenCalledWith(expect.objectContaining({
        stockCode: '600519',
        skills: ['growth_quality'],
      }));
    });
  });

  it('supports keyboard navigation in the strategy menu', async () => {
    vi.mocked(agentApi.getSkills).mockResolvedValue({
      default_skill_id: 'bull_trend',
      skills: [
        { id: 'bull_trend', name: '默认多头趋势', description: '趋势分析' },
        { id: 'growth_quality', name: '成长质量', description: '成长股分析' },
      ],
    });
    vi.mocked(historyApi.getList).mockResolvedValue({
      total: 0,
      page: 1,
      limit: 20,
      items: [],
    });

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    const trigger = await screen.findByRole('button', { name: '策略' });
    fireEvent.keyDown(trigger, { key: 'ArrowDown' });

    const defaultOption = await screen.findByRole('menuitemradio', { name: /默认策略/ });
    await waitFor(() => {
      expect(defaultOption).toHaveFocus();
    });

    const menu = screen.getByRole('menu');
    fireEvent.keyDown(menu, { key: 'ArrowDown' });
    expect(screen.getByRole('menuitemradio', { name: /默认多头趋势/ })).toHaveFocus();

    fireEvent.keyDown(menu, { key: 'End' });
    expect(screen.getByRole('menuitemradio', { name: /成长质量/ })).toHaveFocus();

    fireEvent.keyDown(menu, { key: 'Escape' });
    await waitFor(() => {
      expect(screen.queryByRole('menu')).not.toBeInTheDocument();
    });
    expect(trigger).toHaveFocus();
  });

  it('renders market review history reports with a dedicated markdown view', async () => {
    vi.mocked(historyApi.getList).mockResolvedValue({
      total: 1,
      page: 1,
      limit: 20,
      items: [marketReviewHistoryItem],
    });
    vi.mocked(historyApi.getDetail).mockResolvedValue(marketReviewHistoryReport);
    vi.mocked(historyApi.getMarkdown).mockResolvedValue([
      '# 大盘复盘详情',
      '',
      '## 市场情绪与赚钱效应',
      '',
      '**赚钱效应** 改善',
      '',
      '## 行业/主题轮动',
      '',
      '| 方向 | 状态 |',
      '| --- | --- |',
      '| 半导体 | 轮动增强 |',
    ].join('\n'));

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    await screen.findByText('大盘复盘摘要');
    expect(screen.queryByRole('heading', { name: '大盘复盘详情' })).not.toBeInTheDocument();
    expect(await screen.findByRole('heading', { name: '市场情绪与赚钱效应' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: '行业/主题轮动' })).toBeInTheDocument();
    expect(screen.getByText('赚钱效应')).toBeInTheDocument();
    expect(screen.getByRole('table')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '重新分析' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '追问 AI' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: '重新复盘' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '历史趋势' })).toBeInTheDocument();
    expect(historyApi.getMarkdown).toHaveBeenCalledWith(marketReviewHistoryReport.meta.id);

    expect(analysisApi.analyzeAsync).not.toHaveBeenCalled();
    // R1：可见报告（含大盘复盘）与地址保持一致——自动选择会同步 report 参数。
    expect(navigateMock).toHaveBeenCalledWith(
      expect.objectContaining({ search: expect.stringContaining('report=2') }),
      expect.objectContaining({ replace: true }),
    );
  });

  it('clears live market review output when switching to a history report', async () => {
    vi.mocked(historyApi.getList).mockImplementation((params: { reportType?: string } = {}) => {
      if (params.reportType === 'market_review') {
        return Promise.resolve({
          total: 1,
          page: 1,
          limit: 10,
          items: [marketReviewHistoryItem],
        });
      }
      return Promise.resolve({
        total: 1,
        page: 1,
        limit: 20,
        items: [historyItem],
      });
    });
    vi.mocked(historyApi.getStockBarList).mockResolvedValue({
      total: 1,
      items: [
        {
          id: 1,
          stockCode: '600519',
          stockName: '贵州茅台',
          sentimentScore: 82,
          operationAdvice: '买入',
          analysisCount: 1,
          lastAnalysisTime: '2026-03-18T08:00:00Z',
          reportType: 'detailed',
        },
      ],
    });
    vi.mocked(historyApi.getDetail).mockImplementation((recordId: number) => {
      if (recordId === 2) {
        return Promise.resolve(marketReviewHistoryReport);
      }
      return Promise.resolve(historyReport);
    });
    vi.mocked(historyApi.getMarkdown).mockResolvedValue([
      '# 大盘复盘详情',
      '',
      '## 市场情绪与赚钱效应',
      '',
      '**赚钱效应** 改善',
      '',
      '## 行业/主题轮动',
      '',
      '| 方向 | 状态 |',
      '| --- | --- |',
      '| 半导体 | 轮动增强 |',
    ].join('\n'));
    vi.mocked(analysisApi.triggerMarketReview).mockResolvedValue({
      status: 'accepted',
      sendNotification: true,
      message: '大盘复盘任务已提交',
      taskId: 'task-1',
    });
    vi.mocked(analysisApi.getStatus).mockResolvedValue({
      taskId: 'task-1',
      status: 'completed',
      marketReviewReport: '市场复盘报告示例文本',
    });

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    await screen.findByText('趋势维持强势');

    fireEvent.click(screen.getByRole('button', { name: '大盘复盘' }));

    await waitFor(() => {
      expect(screen.getByText('大盘复盘已完成')).toBeInTheDocument();
      expect(screen.getByText('市场复盘报告示例文本')).toBeInTheDocument();
    });

    const marketHistoryButton = await screen.findByRole('button', { name: /MARKET/ });
    fireEvent.click(marketHistoryButton);

    await waitFor(() => {
      expect(screen.queryByText('市场复盘报告示例文本')).not.toBeInTheDocument();
      expect(screen.queryByText('大盘复盘已完成')).not.toBeInTheDocument();
    });
    expect(await screen.findByText('大盘复盘摘要')).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: '市场情绪与赚钱效应' })).toBeInTheDocument();
    expect(vi.mocked(historyApi.getDetail)).toHaveBeenCalledWith(2);
  });

  describe('home history review deep links and day filter (#176)', () => {
    const deepLinkReport = {
      ...historyReport,
      meta: {
        ...historyReport.meta,
        id: 2,
        queryId: 'q-2',
        stockCode: '000001',
        stockName: '平安银行',
      },
      summary: {
        ...historyReport.summary,
        analysisSummary: '深链指定报告内容',
      },
    };

    it('opens the deep-linked report without auto-selecting the first item', async () => {
      vi.mocked(historyApi.getList).mockResolvedValue({
        total: 2,
        page: 1,
        limit: 20,
        items: [historyItem, { ...historyItem, id: 2, queryId: 'q-2', stockName: '平安银行', stockCode: '000001' }],
        watermark: 2,
        nextCursor: null,
      });
      vi.mocked(historyApi.getDetail).mockResolvedValue(deepLinkReport);

      render(
        <MemoryRouter initialEntries={['/?report=2']}>
          <HomePage />
        </MemoryRouter>,
      );

      await screen.findByText('深链指定报告内容');
      expect(vi.mocked(historyApi.getDetail)).toHaveBeenCalledTimes(1);
      expect(vi.mocked(historyApi.getDetail)).toHaveBeenCalledWith(2);
    });

    it('shows an explicit error state for deleted deep-link reports', async () => {
      vi.mocked(historyApi.getList).mockResolvedValue({
        total: 0,
        page: 1,
        limit: 20,
        items: [],
        watermark: 0,
        nextCursor: null,
      });
      vi.mocked(historyApi.getDetail).mockRejectedValue({
        response: { status: 404, data: { detail: { message: '历史记录不存在或已删除' } } },
      });

      render(
        <MemoryRouter initialEntries={['/?report=99999']}>
          <HomePage />
        </MemoryRouter>,
      );

      expect(await screen.findByText('历史记录不存在或已删除')).toBeInTheDocument();
      expect(vi.mocked(historyApi.getDetail)).toHaveBeenCalledWith(99999);
    });

    it('applies the date query parameter to the report day filter', async () => {
      vi.mocked(historyApi.getList).mockResolvedValue({
        total: 0,
        page: 1,
        limit: 20,
        items: [],
        watermark: 0,
        nextCursor: null,
      });

      render(
        <MemoryRouter initialEntries={['/?date=2026-12-15']}>
          <HomePage />
        </MemoryRouter>,
      );

      await waitFor(() => {
        expect(vi.mocked(historyApi.getList)).toHaveBeenCalledWith(
          expect.objectContaining({ normalOnly: true, reportDay: '2026-12-15', limit: 20 }),
        );
      });
    });

    it('clears a stale store day filter when remounting without a date param', async () => {
      // 路由重进首页（URL 无参数）不得继承全局 store 残留的日筛。
      vi.mocked(historyApi.getList).mockResolvedValue({
        total: 0,
        page: 1,
        limit: 20,
        items: [],
        watermark: 0,
        nextCursor: null,
      });

      useStockPoolStore.setState({ historyReportDay: '2026-12-17' });

      render(
        <MemoryRouter initialEntries={['/']}>
          <HomePage />
        </MemoryRouter>,
      );

      await waitFor(() => {
        expect(vi.mocked(historyApi.getList)).toHaveBeenCalledWith(
          expect.objectContaining({ normalOnly: true, limit: 20 }),
        );
      });
      expect(vi.mocked(historyApi.getList)).not.toHaveBeenCalledWith(
        expect.objectContaining({ reportDay: '2026-12-17' }),
      );
      expect(useStockPoolStore.getState().historyReportDay).toBeNull();
    });

    it('clears stale rows atomically on remount with a different date and keeps failure from resurfacing them', async () => {
      // SPA 生命周期内带不同 ?date 重新进入首页：挂载即原子切换作用域，
      // 旧日期的行/页链不得在新日期名下暴露（含初始请求失败路径）；
      // 挂载切换不发独立请求，初始加载按新筛选恰好执行一次。
      useStockPoolStore.setState({
        historyItems: [{ ...historyItem, id: 21, queryId: 'q-21' }],
        selectedHistoryIds: [21],
        historyNextCursor: 'cursor-17th',
        hasMore: true,
        currentPage: 2,
        historyReportDay: '2026-12-17',
      });

      vi.mocked(historyApi.getList).mockRejectedValue({
        response: { status: 503, data: { detail: { message: '服务暂不可用' } } },
      });

      render(
        <MemoryRouter initialEntries={['/?date=2026-12-18']}>
          <HomePage />
        </MemoryRouter>,
      );

      // 挂载同步清空：不等待网络即不得回显旧行。
      expect(useStockPoolStore.getState().historyItems).toEqual([]);
      expect(useStockPoolStore.getState().historyNextCursor).toBeNull();

      await waitFor(() => {
        expect(vi.mocked(historyApi.getList)).toHaveBeenCalledWith(
          expect.objectContaining({ normalOnly: true, reportDay: '2026-12-18', limit: 20 }),
        );
      });
      // 恰好一次首页列表初始请求：挂载切换不重复发请求
      // （同 mock 上的大盘复盘列表调用不计入）。
      const homeCalls = vi
        .mocked(historyApi.getList)
        .mock.calls.filter(([params]) => (params as { normalOnly?: boolean }).normalOnly === true);
      expect(homeCalls).toHaveLength(1);
      expect(homeCalls[0][0]).toEqual(
        expect.objectContaining({ normalOnly: true, reportDay: '2026-12-18', limit: 20 }),
      );
      // 初始请求失败：错误如实可见，旧数据不回显。
      await waitFor(() => {
        expect(useStockPoolStore.getState().error).not.toBeNull();
      });
      expect(useStockPoolStore.getState().historyItems).toEqual([]);
      expect(useStockPoolStore.getState().selectedHistoryIds).toEqual([]);
    });

    it('updates the day filter and URL from the date input', async () => {
      vi.mocked(historyApi.getList).mockResolvedValue({
        total: 0,
        page: 1,
        limit: 20,
        items: [],
        watermark: 0,
        nextCursor: null,
      });

      render(
        <MemoryRouter initialEntries={['/']}>
          <HomePage />
        </MemoryRouter>,
      );

      const dayInput = await screen.findByLabelText('按上海报告日筛选');
      fireEvent.change(dayInput, { target: { value: '2026-12-16' } });

      await waitFor(() => {
        expect(vi.mocked(historyApi.getList)).toHaveBeenLastCalledWith(
          expect.objectContaining({ normalOnly: true, reportDay: '2026-12-16' }),
        );
      });
      const lastNavigate = navigateMock.mock.calls.at(-1)?.[0] as { search?: string } | undefined;
      expect(lastNavigate?.search).toContain('date=2026-12-16');

      fireEvent.click(screen.getByRole('button', { name: '清除日筛' }));
      await waitFor(() => {
        expect(vi.mocked(historyApi.getList)).toHaveBeenLastCalledWith(
          expect.objectContaining({ normalOnly: true, limit: 20 }),
        );
      });
      const clearNavigate = navigateMock.mock.calls.at(-1)?.[0] as { search?: string } | undefined;
      expect(clearNavigate?.search ?? '').not.toContain('date=');
    });

    it('syncs the stable report id into the URL when selecting a report', async () => {
      vi.mocked(historyApi.getList).mockResolvedValue({
        total: 2,
        page: 1,
        limit: 20,
        items: [historyItem, { ...historyItem, id: 2, queryId: 'q-2', stockName: '平安银行', stockCode: '000001' }],
        watermark: 2,
        nextCursor: null,
      });
      vi.mocked(historyApi.getDetail).mockResolvedValue(historyReport);

      render(
        <MemoryRouter initialEntries={['/']}>
          <HomePage />
        </MemoryRouter>,
      );

      const itemButton = await screen.findByRole('button', { name: /平安银行/ });
      fireEvent.click(itemButton);

      await waitFor(() => {
        expect(vi.mocked(historyApi.getDetail)).toHaveBeenCalledWith(2);
      });
      const lastNavigate = navigateMock.mock.calls.at(-1)?.[0] as { search?: string } | undefined;
      expect(lastNavigate?.search).toContain('report=2');
    });

    it('marks legacy records without report day as unknown timezone', async () => {
      vi.mocked(historyApi.getList).mockResolvedValue({
        total: 1,
        page: 1,
        limit: 20,
        items: [{ ...historyItem, reportDay: null }],
        watermark: 1,
        nextCursor: null,
      });
      vi.mocked(historyApi.getDetail).mockResolvedValue(historyReport);

      render(
        <MemoryRouter initialEntries={['/']}>
          <HomePage />
        </MemoryRouter>,
      );

      expect(await screen.findByText('时区未知')).toBeInTheDocument();
    });

    it('follows the visible report when a batch delete auto-selects the next one', async () => {
      // R1：删除正在查看的报告 A 后自动顺延到 B，地址必须换成 B；
      // 被删 A 的旧链接在别的访问里保持 404（深链不变语义不变）。
      const itemA = { ...historyItem, id: 3, queryId: 'q-3', stockCode: '000001', stockName: '平安银行' };
      const itemB = { ...historyItem, id: 2, queryId: 'q-2' };
      const reportB = {
        ...historyReport,
        meta: { ...historyReport.meta, id: 2, queryId: 'q-2' },
        summary: { ...historyReport.summary, analysisSummary: '顺延后的贵州茅台' },
      };

      useStockPoolStore.setState({
        historyItems: [itemB, itemA],
        selectedReport: {
          ...historyReport,
          meta: { ...historyReport.meta, id: 3, queryId: 'q-3', stockCode: '000001', stockName: '平安银行' },
        },
        selectedHistoryIds: [3],
      });
      vi.mocked(historyApi.getList)
        .mockResolvedValueOnce({
          total: 2,
          page: 1,
          limit: 20,
          items: [itemB, itemA],
          watermark: 3,
          nextCursor: null,
        })
        .mockResolvedValue({
          total: 1,
          page: 1,
          limit: 20,
          items: [itemB],
          watermark: 2,
          nextCursor: null,
        });
      vi.mocked(historyApi.deleteRecords).mockResolvedValue({ deleted: 1 });
      vi.mocked(historyApi.getDetail).mockResolvedValue(reportB);

      render(
        <MemoryRouter initialEntries={['/']}>
          <HomePage />
        </MemoryRouter>,
      );

      // R2：入口携带的选中 A（id3）是会话间残留，不推进地址；地址只在
      // 本会话内真实选择（删除顺延到 B）后变化。
      await screen.findByText('趋势维持强势');

      const historyPanel = within(screen.getByTestId('home-history-list-scroll'));
      fireEvent.click(historyPanel.getByRole('button', { name: '删除' }));

      await waitFor(() => {
        expect(historyApi.deleteRecords).toHaveBeenCalledWith([3]);
      });
      await waitFor(
        () => {
          expect(vi.mocked(historyApi.getDetail)).toHaveBeenLastCalledWith(2);
        },
        { timeout: 3000 },
      );
      await screen.findByText('顺延后的贵州茅台');
      expect(vi.mocked(historyApi.getDetail)).toHaveBeenLastCalledWith(2);
      const lastNavigate = navigateMock.mock.calls.at(-1)?.[0] as { search?: string } | undefined;
      expect(lastNavigate?.search).toContain('report=2');
    });

    it('keeps a direct 404 target URL on warm entry with a different stale selection', async () => {
      // R2：全局残留的是另一份报告 B(#2) 时，带直连目标 ?report=3 的入口
      // 不得把地址改写成 #2；陈旧正文清除、目标地址保持、404 明确可见。
      const staleB = {
        ...historyReport,
        meta: { ...historyReport.meta, id: 2, queryId: 'q-2' },
        summary: { ...historyReport.summary, analysisSummary: '残留的B正文' },
      };
      useStockPoolStore.setState({ selectedReport: staleB });
      vi.mocked(historyApi.getList).mockResolvedValue({
        total: 0,
        page: 1,
        limit: 20,
        items: [],
        watermark: 0,
        nextCursor: null,
      });
      vi.mocked(historyApi.getDetail).mockRejectedValue({
        response: { status: 404, data: { detail: { message: '历史记录不存在' } } },
      });

      render(
        <MemoryRouter initialEntries={['/?report=3']}>
          <HomePage />
        </MemoryRouter>,
      );

      await screen.findByText('历史记录不存在');
      // 直连目标入口不得触发任何指向陈旧选择 #2 的地址改写；
      // 初始地址 report=3 保持不变（无 navigate 调用即未改写）。
      for (const [to] of navigateMock.mock.calls) {
        expect((to as { search?: string }).search ?? '').not.toContain('report=2');
      }
      expect(screen.queryByText('残留的B正文')).not.toBeInTheDocument();
    });

    it('starts the deep-link detail independently of the initial list', async () => {
      // R1 补充：初始列表被延迟时，晚到的个股栏点击（较新的请求世代）
      // 必须胜过深链选择；列表释放后可见报告与地址仍是被点击的报告。
      const deepLinkReport = {
        ...historyReport,
        meta: { ...historyReport.meta, id: 3, queryId: 'q-3', stockCode: '000001', stockName: '平安银行' },
      };
      const clickedReport = {
        ...historyReport,
        meta: { ...historyReport.meta, id: 2, queryId: 'q-2' },
        summary: { ...historyReport.summary, analysisSummary: '用户点击的贵州茅台' },
      };

      let releaseList: (value: unknown) => void = () => {};
      const listPromise = new Promise((resolve) => {
        releaseList = resolve;
      });
      vi.mocked(historyApi.getList).mockReturnValue(listPromise as never);
      vi.mocked(historyApi.getStockBarList).mockResolvedValue({
        total: 1,
        items: [
          {
            id: 2,
            stockCode: '600519',
            stockName: '贵州茅台',
            analysisCount: 1,
            lastAnalysisTime: '2026-03-18T08:00:00Z',
          },
        ],
      });
      vi.mocked(historyApi.getDetail)
        .mockResolvedValueOnce(deepLinkReport)
        .mockResolvedValueOnce(clickedReport);

      render(
        <MemoryRouter initialEntries={['/?report=3']}>
          <HomePage />
        </MemoryRouter>,
      );

      const stockBarButton = await screen.findByRole('button', {
        name: '贵州茅台 600519 历史记录',
      });
      fireEvent.click(stockBarButton);
      await screen.findByText('用户点击的贵州茅台');

      releaseList({
        total: 1,
        page: 1,
        limit: 20,
        items: [{ ...historyItem, id: 3, queryId: 'q-3', stockCode: '000001', stockName: '平安银行' }],
        watermark: 3,
        nextCursor: null,
      });
      await screen.findByText('用户点击的贵州茅台');
      expect(vi.mocked(historyApi.getDetail)).toHaveBeenLastCalledWith(2);
      const lastNavigate = navigateMock.mock.calls.at(-1)?.[0] as { search?: string } | undefined;
      expect(lastNavigate?.search).toContain('report=2');
    });

    it('does not clear a newer selection when a stock delete resolves late', async () => {
      // R2 补审：按股票删除在途期间用户选中的新报告，不得被闭包捕获的
      // 旧选择在决议时误清。
      const maotaiReport = {
        ...historyReport,
        meta: { ...historyReport.meta, id: 1, queryId: 'q-1' },
        summary: { ...historyReport.summary, analysisSummary: '新选的茅台报告' },
      };
      useStockPoolStore.setState({
        selectedReport: {
          ...historyReport,
          meta: {
            ...historyReport.meta,
            id: 3,
            queryId: 'q-3',
            stockCode: '000001',
            stockName: '平安银行',
          },
        },
      });
      vi.mocked(historyApi.getStockBarList).mockResolvedValue({
        total: 2,
        items: [
          {
            id: 1,
            stockCode: '600519',
            stockName: '贵州茅台',
            analysisCount: 1,
            lastAnalysisTime: '2026-03-18T08:00:00Z',
          },
          {
            id: 3,
            stockCode: '000001',
            stockName: '平安银行',
            analysisCount: 1,
            lastAnalysisTime: '2026-03-18T08:00:00Z',
          },
        ],
      });
      vi.mocked(historyApi.getList).mockResolvedValue({
        total: 1,
        page: 1,
        limit: 20,
        items: [],
        watermark: 0,
        nextCursor: null,
      });

      let releaseDelete: (value: { deleted: number }) => void = () => {};
      const deletePromise = new Promise<{ deleted: number }>((resolve) => {
        releaseDelete = resolve;
      });
      vi.mocked(historyApi.deleteByCode).mockReturnValueOnce(deletePromise);
      vi.mocked(historyApi.getDetail).mockResolvedValue(maotaiReport);

      render(
        <MemoryRouter initialEntries={['/']}>
          <HomePage />
        </MemoryRouter>,
      );

      fireEvent.click(
        await screen.findByRole('button', { name: '删除 平安银行 历史记录' }),
      );
      fireEvent.click(
        await screen.findByRole('button', { name: '贵州茅台 600519 历史记录' }),
      );
      await screen.findByText('新选的茅台报告');

      releaseDelete({ deleted: 2 });
      await waitFor(() => {
        expect(useStockPoolStore.getState().selectedReport?.meta.id).toBe(1);
      });
      expect(vi.mocked(historyApi.getDetail)).toHaveBeenLastCalledWith(1);
      const lastNavigate = navigateMock.mock.calls.at(-1)?.[0] as { search?: string } | undefined;
      expect(lastNavigate?.search).toContain('report=1');
    });

    it('does not move a user who left Home when a delete ack resolves late', async () => {
      // R2 最终补审：删除 ACK 在途期间用户已通过侧栏离开首页（去缠论），
      // 迟到决议不得再发起路由跳转把用户拽回首页。
      useStockPoolStore.setState({ selectedReport: historyReport });
      vi.mocked(historyApi.getStockBarList).mockResolvedValue({
        total: 1,
        items: [
          {
            id: 1,
            stockCode: '600519',
            stockName: '贵州茅台',
            analysisCount: 1,
            lastAnalysisTime: '2026-03-18T08:00:00Z',
          },
        ],
      });
      vi.mocked(historyApi.getList).mockResolvedValue({
        total: 0,
        page: 1,
        limit: 20,
        items: [],
        watermark: 0,
        nextCursor: null,
      });

      let releaseDelete: (value: { deleted: number }) => void = () => {};
      const deletePromise = new Promise<{ deleted: number }>((resolve) => {
        releaseDelete = resolve;
      });
      let releaseDelete2: (value: { deleted: number }) => void = () => {};
      const deletePromise2 = new Promise<{ deleted: number }>((resolve) => {
        releaseDelete2 = resolve;
      });
      vi.mocked(historyApi.deleteByCode)
        .mockReturnValueOnce(deletePromise)
        .mockReturnValueOnce(deletePromise2);
      vi.mocked(historyApi.getDetail).mockResolvedValue(historyReport);

      // R3：真实开发入口是 StrictMode（同一实例 setup→cleanup→setup，
      // ref 不重建），用它包裹同时验证两面：仍挂载时迟到 ACK 照常清除
      // 被删的可见报告；卸载后的迟到 ACK 不发起路由跳转。
      const view = render(
        <StrictMode>
          <MemoryRouter initialEntries={['/']}>
            <HomePage />
          </MemoryRouter>
        </StrictMode>,
      );

      fireEvent.click(
        await screen.findByRole('button', { name: '删除 贵州茅台 历史记录' }),
      );
      releaseDelete({ deleted: 1 });
      await waitFor(() => {
        expect(useStockPoolStore.getState().selectedReport).toBeNull();
      });

      // R4 升级：二次删除前先重选一份有效可见报告（懒路由边界下回调
      // 须有真实匹配的被选记录，才可能误导航）。
      fireEvent.click(
        screen.getByRole('button', { name: '贵州茅台 600519 历史记录' }),
      );
      await waitFor(() => {
        expect(useStockPoolStore.getState().selectedReport?.meta.id).toBe(1);
      });

      // 二次删除在途时模拟浏览器路由已迁往 /chanlun（懒加载中，旧 Home
      // 仍未卸载），随后释放 ACK：pathname 守卫须拦截回导航，用户停留在
      // 缠论；之后再卸载，实例守卫不产生额外导航。
      fireEvent.click(
        screen.getByRole('button', { name: '删除 贵州茅台 历史记录' }),
      );
      window.history.replaceState(null, '', '/chanlun');
      const callsBeforeLeave = navigateMock.mock.calls.length;
      releaseDelete2({ deleted: 2 });
      await new Promise((resolve) => setTimeout(resolve, 50));

      expect(navigateMock.mock.calls.length).toBe(callsBeforeLeave);
      expect(window.location.pathname).toBe('/chanlun');
      // R5：原首页失去导航权威时，被删报告的缓存正文仍须从全局 store
      // 对账清除——重开干净首页不再见已删除正文。
      expect(useStockPoolStore.getState().selectedReport).toBeNull();
      view.unmount();
      await new Promise((resolve) => setTimeout(resolve, 50));
      expect(navigateMock.mock.calls.length).toBe(callsBeforeLeave);
    });

    it('merges the async report-only URL patch into the latest route', async () => {
      // R2 最终补审：按股票删除在途期间用户改了日筛，删除决议发出的
      // report-only 补丁必须并入最新路由（保留新日期、只清 report），
      // 不把日期打回闭包捕获的旧值。
      useStockPoolStore.setState({
        selectedReport: historyReport,
      });
      vi.mocked(historyApi.getStockBarList).mockResolvedValue({
        total: 1,
        items: [
          {
            id: 1,
            stockCode: '600519',
            stockName: '贵州茅台',
            analysisCount: 1,
            lastAnalysisTime: '2026-03-18T08:00:00Z',
          },
        ],
      });
      vi.mocked(historyApi.getList).mockResolvedValue({
        total: 0,
        page: 1,
        limit: 20,
        items: [],
        watermark: 0,
        nextCursor: null,
      });

      let releaseDelete: (value: { deleted: number }) => void = () => {};
      const deletePromise = new Promise<{ deleted: number }>((resolve) => {
        releaseDelete = resolve;
      });
      vi.mocked(historyApi.deleteByCode).mockReturnValueOnce(deletePromise);
      vi.mocked(historyApi.getDetail).mockResolvedValue(historyReport);

      render(
        <MemoryRouter initialEntries={['/?report=1']}>
          <HomePage />
        </MemoryRouter>,
      );

      fireEvent.click(
        await screen.findByRole('button', { name: '删除 贵州茅台 历史记录' }),
      );
      // 模拟真实路由在用户改日筛前后的最新地址（mock navigate 不更新
      // window.location，由测试手动置入：改筛前 12-17、改筛后 12-16）。
      window.history.replaceState(null, '', '/?report=1&date=2026-12-17');
      fireEvent.change(await screen.findByLabelText('按上海报告日筛选'), {
        target: { value: '2026-12-16' },
      });
      window.history.replaceState(null, '', '/?report=1&date=2026-12-16');
      await waitFor(() => {
        expect(useStockPoolStore.getState().historyReportDay).toBe('2026-12-16');
      });

      releaseDelete({ deleted: 1 });
      await waitFor(() => {
        expect(useStockPoolStore.getState().selectedReport).toBeNull();
      });

      const lastNavigate = navigateMock.mock.calls.at(-1)?.[0] as { search?: string } | undefined;
      expect(lastNavigate?.search).toContain('date=2026-12-16');
      expect(lastNavigate?.search).not.toContain('date=2026-12-17');
      expect(lastNavigate?.search).not.toContain('report=');
    });

    it('reconciles the list and the visible report after a stock-bar delete', async () => {
      // R1：个股栏按股票删除走显式对账刷新（翻页链中也生效），并在被删
      // 股票正是当前报告时清空选择与地址，详情区不残留已删除正文。
      useStockPoolStore.setState({
        historyItems: [historyItem],
        selectedReport: historyReport,
        currentPage: 2,
        historyNextCursor: 'cursor-page-2',
        hasMore: true,
      });
      vi.mocked(historyApi.deleteByCode).mockResolvedValue({ deleted: 5 });
      vi.mocked(historyApi.getStockBarList).mockResolvedValue({
        total: 1,
        items: [
          {
            id: 1,
            stockCode: '600519',
            stockName: '贵州茅台',
            analysisCount: 1,
            lastAnalysisTime: '2026-03-18T08:00:00Z',
          },
        ],
      });
      vi.mocked(historyApi.getList).mockResolvedValue({
        total: 0,
        page: 1,
        limit: 20,
        items: [],
        watermark: 0,
        nextCursor: null,
      });

      render(
        <MemoryRouter initialEntries={['/?report=1']}>
          <HomePage />
        </MemoryRouter>,
      );

      const deleteButton = await screen.findByRole('button', {
        name: '删除 贵州茅台 历史记录',
      });
      fireEvent.click(deleteButton);

      await waitFor(() => {
        expect(historyApi.deleteByCode).toHaveBeenCalledWith('600519');
        expect(useStockPoolStore.getState().selectedReport).toBeNull();
        expect(useStockPoolStore.getState().currentPage).toBe(1);
        expect(useStockPoolStore.getState().historyItems).toEqual([]);
      });
      const lastNavigate = navigateMock.mock.calls.at(-1)?.[0] as { search?: string } | undefined;
      expect(lastNavigate?.search ?? '').not.toContain('report=');
    });

    it('renders known records in Asia/Shanghai regardless of browser timezone', async () => {
      // DB UTC 2026-12-15T16:00Z → 上海 12/16 00:00（浏览器在洛杉矶也一致）。
      vi.mocked(historyApi.getList).mockResolvedValue({
        total: 1,
        page: 1,
        limit: 20,
        items: [
          {
            ...historyItem,
            createdAt: '2026-12-15T08:00:00',
            createdAtUtc: '2026-12-15T16:00:00',
            reportDay: '2026-12-16',
          },
        ],
        watermark: 1,
        nextCursor: null,
      });
      vi.mocked(historyApi.getDetail).mockResolvedValue(historyReport);

      render(
        <MemoryRouter initialEntries={['/?date=2026-12-16']}>
          <HomePage />
        </MemoryRouter>,
      );

      expect(await screen.findByText('2026/12/16 00:00')).toBeInTheDocument();
      expect(screen.getByText('上海')).toBeInTheDocument();
      expect(screen.queryByText('时区未知')).not.toBeInTheDocument();
    });
  });
});
