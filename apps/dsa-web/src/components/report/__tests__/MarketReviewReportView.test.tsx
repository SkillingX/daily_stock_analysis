import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { AnalysisReport, MarketReviewPayload } from '../../../types/analysis';
import { MarketReviewReportView } from '../MarketReviewReportView';
import { historyApi } from '../../../api/history';

vi.mock('../../../api/history', () => ({
  historyApi: {
    getMarkdown: vi.fn(),
  },
}));

const englishMarketReviewReport: AnalysisReport = {
  meta: {
    queryId: 'market-review-q-1',
    stockCode: 'MARKET',
    stockName: 'Market Review',
    reportType: 'market_review',
    reportLanguage: 'en',
    createdAt: '2026-03-18T08:00:00Z',
  },
  summary: {
    analysisSummary: '',
    operationAdvice: '',
    trendPrediction: '',
    sentimentScore: undefined as unknown as number,
  },
};

const combinedMarketReviewPayload: MarketReviewPayload = {
  version: 1,
  kind: 'market_review',
  region: 'cn,hk',
  language: 'zh',
  rootTitle: '大盘复盘',
  markets: {
    cn: {
      title: 'A股市场',
      breadth: {
        upCount: 3120,
        downCount: 1420,
        limitUpCount: 72,
        limitDownCount: 4,
        totalAmount: 9600,
        turnoverUnit: '亿元',
      },
      indices: [{
        code: '000300',
        name: '沪深300',
        current: 3920.2,
        changePct: 1.2,
        high: 3940.5,
        low: 3860.1,
      }],
    },
    hk: {
      title: '港股市场',
      breadth: {
        upCount: 680,
        downCount: 410,
        limitUpCount: 0,
        limitDownCount: 0,
        totalAmount: 1180,
        turnoverUnit: '亿港元',
      },
      indices: [{
        code: 'HSI',
        name: '恒生指数',
        current: 18920.4,
        changePct: -0.5,
        high: 19050.2,
        low: 18780.3,
      }],
    },
  },
};

const noBreadthMarketReviewPayload: MarketReviewPayload = {
  version: 1,
  kind: 'market_review',
  region: 'us',
  language: 'en',
  title: 'Market Review',
  rootTitle: 'Market Review',
  indices: [{
    code: 'SPX',
    name: 'S&P 500',
    current: 5200,
    changePct: 0.68,
    high: 5235.2,
    low: 5170.4,
  }],
  sectors: {
    top: [{ name: 'Technology', changePct: 1.9 }],
    bottom: [{ name: 'Energy', changePct: -0.8 }],
  },
  news: [],
  sections: [],
};

describe('MarketReviewReportView', () => {
  it('uses localized summary card labels and fallbacks for English reports', () => {
    render(
      <MarketReviewReportView
        report={englishMarketReviewReport}
        content="# Market Review"
        reportLanguage="en"
      />,
    );

    expect(screen.getByText('Review Summary')).toBeInTheDocument();
    expect(screen.getByText('No review summary yet')).toBeInTheDocument();
    expect(screen.getByText('Market Sentiment')).toBeInTheDocument();
    expect(screen.getByText('No score yet')).toBeInTheDocument();
    expect(screen.getByText('Rotation & Funds')).toBeInTheDocument();
    expect(screen.getByText('No rotation view yet')).toBeInTheDocument();
    expect(screen.getByText('Risks & Watchlist')).toBeInTheDocument();
    expect(screen.getByText('No key observations yet')).toBeInTheDocument();
    expect(screen.queryByText('复盘摘要')).not.toBeInTheDocument();
    expect(screen.queryByText('暂无摘要')).not.toBeInTheDocument();
  });

  it('renders structured data for every market in a combined market review payload', () => {
    render(
      <MarketReviewReportView
        payload={combinedMarketReviewPayload}
        content="# 大盘复盘"
        reportLanguage="zh"
      />,
    );

    expect(screen.getByText('A股市场')).toBeInTheDocument();
    expect(screen.getByText('港股市场')).toBeInTheDocument();
    expect(screen.getByText('沪深300')).toBeInTheDocument();
    expect(screen.getByText('恒生指数')).toBeInTheDocument();
    expect(screen.getByText('3120')).toBeInTheDocument();
    expect(screen.getByText('680')).toBeInTheDocument();
  });

  it('localizes structured market data labels for Chinese reports', () => {
    render(
      <MarketReviewReportView
        payload={combinedMarketReviewPayload}
        content="# 大盘复盘"
        reportLanguage="zh"
      />,
    );

    expect(screen.getByText('结构化大盘数据')).toBeInTheDocument();
    expect(screen.getAllByText('上涨家数')).toHaveLength(2);
    expect(screen.getAllByText('下跌家数')).toHaveLength(2);
    expect(screen.getAllByText('涨停/跌停')).toHaveLength(2);
    expect(screen.getAllByText('成交额')).toHaveLength(2);
    expect(screen.getAllByText('指数')).toHaveLength(2);
    expect(screen.getAllByText('最新')).toHaveLength(2);
    expect(screen.getAllByText('涨跌幅')).toHaveLength(2);
    expect(screen.getAllByText('高/低')).toHaveLength(2);
    expect(screen.queryByText('Structured Market Data')).not.toBeInTheDocument();
    expect(screen.queryByText('Advancers')).not.toBeInTheDocument();
    expect(screen.queryByText('Index')).not.toBeInTheDocument();
  });

  it('shows "No data" when breadth is not available for a market review payload', () => {
    render(
      <MarketReviewReportView
        payload={noBreadthMarketReviewPayload}
        content="# Market Review"
        reportLanguage="en"
      />,
    );

    expect(screen.getByText('Structured Market Data')).toBeInTheDocument();
    expect(screen.getByText('No data')).toBeInTheDocument();
    expect(screen.getByText('S&P 500')).toBeInTheDocument();
    expect(screen.queryByText('Advancers')).not.toBeInTheDocument();
    expect(screen.queryByText('Decliners')).not.toBeInTheDocument();
  });

  it('renders partial breadth with dashes for missing fields and keeps real zeros', () => {
    // issue #177 复审：真实旧 #171 基线包形状（invalid-price-positive-amount）
    // ——仅成交额、无涨跌家数、整包一个中性统计观测时点（无分组键）。
    const partialBreadthPayload: MarketReviewPayload = {
      version: 1,
      kind: 'market_review',
      region: 'cn',
      language: 'en',
      title: 'A股市场',
      breadth: {
        totalAmount: 12,
        turnoverUnit: '亿',
        observedTradeDate: '2026-12-16',
        observedAt: null,
      },
      indices: [{
        code: '000300',
        name: '沪深300',
        current: 3920.2,
        changePct: 1.2,
        high: 3940.5,
        low: 3860.1,
      }],
    };

    render(
      <MarketReviewReportView
        payload={partialBreadthPayload}
        content="# Market Review"
        reportLanguage="en"
      />,
    );

    expect(screen.getByText('Advancers')).toBeInTheDocument();
    expect(screen.getByText('12 亿')).toBeInTheDocument();
    // 缺失家数逐项占位符，不伪造数值。
    expect(screen.getByText('- / -')).toBeInTheDocument();
    // 缺失成交额只显示占位符，不得出现单位跟随占位符的假数值。
    expect(screen.queryByText('- 亿')).not.toBeInTheDocument();
    // 旧整包统计时钟（无 firstObservedAt 分组键）用中性「统计」标签披露。
    expect(screen.getByText('Stats observed date: 2026-12-16 · Stats observed time: unknown')).toBeInTheDocument();
    expect(screen.queryByText('No data')).not.toBeInTheDocument();
  });

  it('shows unknown observation date when the payload discloses missing fields only', () => {
    const missingOnlyPayload: MarketReviewPayload = {
      version: 1,
      kind: 'market_review',
      region: 'cn',
      language: 'en',
      title: 'A股市场',
      breadth: {
        upCount: 1,
        downCount: 1,
        flatCount: 1,
        limitUpCount: 0,
        limitDownCount: 0,
        totalAmount: null,
        turnoverUnit: 'CNY 100m',
        missing: ['total_amount'],
        observedTradeDate: null,
        observedAt: null,
      },
      indices: [],
    };

    render(
      <MarketReviewReportView
        payload={missingOnlyPayload}
        content="# Market Review"
        reportLanguage="en"
      />,
    );

    expect(screen.getByText('Stats observed date: unknown · Stats observed time: unknown')).toBeInTheDocument();
  });

  it('uses group labels for the modern packet whose grouped clock is explicitly null', () => {
    // 显式 null 亦为新分组包：用家数组组标签，未知如实披露，不夸大证据。
    const modernNullPayload: MarketReviewPayload = {
      version: 1,
      kind: 'market_review',
      region: 'cn',
      language: 'en',
      title: 'A股市场',
      breadth: {
        upCount: 1,
        downCount: 1,
        flatCount: 1,
        limitUpCount: 0,
        limitDownCount: 0,
        totalAmount: null,
        turnoverUnit: 'CNY 100m',
        missing: ['total_amount'],
        observedTradeDate: null,
        observedAt: null,
        firstObservedAt: null,
      },
      indices: [],
    };

    render(
      <MarketReviewReportView
        payload={modernNullPayload}
        content="# Market Review"
        reportLanguage="en"
      />,
    );

    expect(screen.getByText('Breadth observed date: unknown · Breadth observed time: unknown')).toBeInTheDocument();
    expect(screen.queryByText(/Stats observed date:/)).not.toBeInTheDocument();
  });

  it('hides observation metadata for legacy payloads without the fields', () => {
    const legacyPayload: MarketReviewPayload = {
      version: 1,
      kind: 'market_review',
      region: 'cn',
      language: 'en',
      title: 'A股市场',
      breadth: {
        upCount: 1,
        downCount: 1,
        flatCount: 1,
        limitUpCount: 0,
        limitDownCount: 0,
        totalAmount: 21,
        turnoverUnit: 'CNY 100m',
      },
      indices: [],
    };

    render(
      <MarketReviewReportView
        payload={legacyPayload}
        content="# Market Review"
        reportLanguage="en"
      />,
    );

    expect(screen.getByText('Advancers')).toBeInTheDocument();
    expect(screen.queryByText(/Breadth observed date:/)).not.toBeInTheDocument();
  });

  it('opens run flow for historical market review records', () => {
    const onOpenRunFlow = vi.fn();

    render(
      <MarketReviewReportView
        payload={combinedMarketReviewPayload}
        content="# 大盘复盘"
        recordId={7}
        reportLanguage="zh"
        onOpenRunFlow={onOpenRunFlow}
      />,
    );

    fireEvent.click(screen.getByRole('button', { name: '查看历史记录 7 运行流' }));

    expect(onOpenRunFlow).toHaveBeenCalledWith(7);
  });
});

describe('MarketReviewReportView issue #177 field provenance', () => {
  const provenancePayload: MarketReviewPayload = {
    version: 1,
    kind: 'market_review',
    region: 'cn',
    language: 'zh',
    title: 'A股市场',
    breadth: {
      upCount: 3000,
      downCount: 800,
      limitUpCount: 12,
      limitDownCount: 3,
      totalAmount: 26000,
      turnoverUnit: '亿',
      observedTradeDate: '2026-12-17',
      observedAt: '2026-12-17T10:43:00+08:00',
      firstObservedAt: '2026-12-17T10:43:00+08:00',
      amountObservedTradeDate: '2026-12-17',
      amountObservedAt: '2026-12-17T14:03:00+08:00',
    },
    indices: [
      {
        code: '000001',
        name: '上证指数',
        current: 3950.7,
        changePct: 0,
        observedAt: '2026-12-17T10:42:00+08:00',
      },
      {
        code: '399001',
        name: '深证成指',
        current: 13600.1,
        changePct: null,
        observedAt: null,
      },
    ],
    sections: [],
  };

  it('renders null changePct as missing and keeps true zero', () => {
    render(
      <MarketReviewReportView
        payload={provenancePayload}
        content="# 大盘复盘"
        reportLanguage="zh"
      />,
    );

    // 真实平盘 0 保留为 0%，缺失渲染为占位符而不是 "null%"。
    expect(screen.getByText('0%')).toBeInTheDocument();
    // 缺失涨跌幅与缺失观测时点共用占位符（各一处以上）。
    expect(screen.getAllByText('—').length).toBeGreaterThanOrEqual(2);
    expect(screen.queryByText('null%')).not.toBeInTheDocument();
  });

  it('shows per-index observed time and separated amount-group clock', () => {
    render(
      <MarketReviewReportView
        payload={provenancePayload}
        content="# 大盘复盘"
        reportLanguage="zh"
      />,
    );

    expect(screen.getByText('指数观测时点')).toBeInTheDocument();
    expect(screen.getByText('2026-12-17T10:42:00+08:00')).toBeInTheDocument();
    // 观测行一条文本内分组呈现：家数组与成交额组各自标注。
    const observedLine = screen.getByText(/家数组观测日:/);
    expect(observedLine.textContent).toContain('家数组观测时点: 2026-12-17T10:43:00+08:00');
    expect(observedLine.textContent).toContain('成交额组观测时点: 2026-12-17T14:03:00+08:00');
  });
});

describe('MarketReviewReportView #177 revision malformed fallback', () => {
  it('keeps legacy Markdown when a stored payload sections has the wrong type', () => {
    const malformedPayload = {
      version: 1,
      kind: 'market_review',
      region: 'cn',
      language: 'zh',
      title: 'A股市场',
      sections: 'malformed',
      markdownReport: '## 2026-12-17 大盘复盘\n\n### 一、盘面总览\n正文可读。',
    } as unknown as MarketReviewPayload;

    render(
      <MarketReviewReportView
        payload={malformedPayload}
        reportLanguage="zh"
      />,
    );

    expect(screen.getByText('正文可读。')).toBeInTheDocument();
  });
});

describe('MarketReviewReportView #177 review3 recorded ingress', () => {
  const baseReport: AnalysisReport = {
    meta: {
      queryId: 'q-recorded',
      stockCode: 'MARKET',
      stockName: '大盘复盘',
      reportType: 'market_review',
      reportLanguage: 'zh',
      createdAt: '2026-12-17T15:20:00Z',
    },
    summary: {
      analysisSummary: '',
      operationAdvice: '',
      trendPrediction: '',
      sentimentScore: undefined as unknown as number,
    },
  };

  it('requests history markdown when structured sections are not usable (real recorded ingress)', async () => {
    vi.mocked(historyApi.getMarkdown).mockResolvedValue('## 历史正文\n\n可读正文。');
    const payload = {
      version: 1,
      kind: 'market_review',
      region: 'cn',
      language: 'zh',
      title: 'A股市场',
      sections: 'malformed',
    } as unknown as MarketReviewPayload;

    render(
      <MarketReviewReportView
        report={baseReport}
        recordId={7}
        payload={payload}
        reportLanguage="zh"
      />,
    );

    // 筛选后的结构化章节为空且无嵌入 Markdown：回读历史 Markdown 并展示。
    expect(await screen.findByText('可读正文。')).toBeInTheDocument();
    expect(historyApi.getMarkdown).toHaveBeenCalledWith(7);
  });

  it('keeps valid sections from an array containing null and non-string members', () => {
    const payload = {
      version: 1,
      kind: 'market_review',
      region: 'cn',
      language: 'zh',
      title: 'A股市场',
      sections: [
        null,
        { title: 123, markdown: '正文甲' },
        { title: '章节乙', markdown: 456 },
        { title: '章节丙', markdown: '正文丙' },
      ],
      markdownReport: '## 最终嵌入正文\n\n章节内容。',
    } as unknown as MarketReviewPayload;

    render(
      <MarketReviewReportView
        payload={payload}
        reportLanguage="zh"
      />,
    );

    expect(screen.getByText('正文丙')).toBeInTheDocument();
    expect(screen.queryByText('正文甲')).not.toBeInTheDocument();
    expect(screen.queryByText('456')).not.toBeInTheDocument();
  });
});

describe('MarketReviewReportView #177 review3 blank embedded markdown', () => {
  it('falls back to history markdown when embedded markdown is blank', async () => {
    const { historyApi } = await import('../../../api/history');
    vi.mocked(historyApi.getMarkdown).mockResolvedValue('## HTTP 正文\n\n历史可读。');
    const payload = {
      version: 1,
      kind: 'market_review',
      region: 'cn',
      language: 'zh',
      title: 'A股市场',
      sections: [],
      markdownReport: '   ',
    } as unknown as MarketReviewPayload;

    render(
      <MarketReviewReportView
        report={{
          meta: {
            queryId: 'q-blank',
            stockCode: 'MARKET',
            stockName: '大盘复盘',
            reportType: 'market_review',
            reportLanguage: 'zh',
            createdAt: '2026-12-17T15:20:00Z',
          },
          summary: {
            analysisSummary: '',
            operationAdvice: '',
            trendPrediction: '',
            sentimentScore: undefined as unknown as number,
          },
        }}
        recordId={9}
        payload={payload}
        reportLanguage="zh"
      />,
    );

    expect(await screen.findByText('历史可读。')).toBeInTheDocument();
    expect(historyApi.getMarkdown).toHaveBeenCalledWith(9);
  });

  it('ignores raw empty markets objects without structured content', () => {
    const payload = {
      version: 1,
      kind: 'market_review',
      region: 'cn',
      language: 'zh',
      title: 'A股市场',
      markets: {},
    } as unknown as MarketReviewPayload;

    render(
      <MarketReviewReportView
        report={{
          meta: {
            queryId: 'q-empty-markets',
            stockCode: 'MARKET',
            stockName: '大盘复盘',
            reportType: 'market_review',
            reportLanguage: 'zh',
            createdAt: '2026-12-17T15:20:00Z',
          },
          summary: {
            analysisSummary: '',
            operationAdvice: '',
            trendPrediction: '',
            sentimentScore: undefined as unknown as number,
          },
        }}
        content={'## 任务正文\n\n即时文本。'}
        payload={payload}
        reportLanguage="zh"
      />,
    );

    console.log('BODY_TEXT:', JSON.stringify(document.body.textContent).slice(0, 900));
    expect(screen.getByText('即时文本。')).toBeInTheDocument();
  });
});
