import type React from 'react';
import { useState, useEffect, useCallback, useRef } from 'react';
import type { ParsedApiError } from '../../api/error';
import { getParsedApiError } from '../../api/error';
import { ApiErrorAlert, Card } from '../common';
import { DashboardPanelHeader, DashboardStateBlock } from '../dashboard';
import { historyApi } from '../../api/history';
import type {
  NewsIntelItem,
  NewsIntelResponse,
  NewsEvidenceClass,
  ReportLanguage,
} from '../../types/analysis';
import { getReportText, normalizeReportLanguage } from '../../utils/reportLanguage';

interface ReportNewsProps {
  recordId?: number;  // 分析历史记录主键 ID
  limit?: number;
  language?: ReportLanguage;
}

const NEWS_SOURCE_TEXT = {
  zh: {
    sourceHint: '是否用于分析以输入数据块为准。',
    adoptedGroup: '本次采用',
    supplementGroup: '后补',
    unknownTag: '归属未知',
  },
  en: {
    sourceHint: 'Analysis input is shown in Input Blocks.',
    adoptedGroup: 'Adopted',
    supplementGroup: 'Supplemental',
    unknownTag: 'Unknown attribution',
  },
} as const;

interface NewsEntryProps {
  item: NewsIntelItem;
  openLinkText: string;
}

const NewsEntry: React.FC<NewsEntryProps> = ({ item, openLinkText }) => (
  <div className="home-subpanel home-news-item group p-4">
    <div className="flex items-start justify-between gap-3">
      <div className="flex-1 min-w-0 text-left">
        <p className="home-news-title text-sm font-medium leading-6 text-foreground text-left">
          {item.title}
        </p>
        {item.snippet && (
          <p className="home-news-snippet mt-2 text-sm leading-6 text-secondary-text text-left overflow-hidden [display:-webkit-box] [-webkit-line-clamp:3] [-webkit-box-orient:vertical]">
            {item.snippet}
          </p>
        )}
      </div>
      {item.url && (
        <a
          href={item.url}
          target="_blank"
          rel="noopener noreferrer"
          className="home-accent-pill-link shrink-0 whitespace-nowrap px-2.5 py-1 text-xs"
          aria-label={openLinkText}
        >
          {openLinkText}
          <svg className="w-3.5 h-3.5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
            <path
              strokeLinecap="round"
              strokeLinejoin="round"
              strokeWidth={2}
              d="M14 3h7m0 0v7m0-7L10 14"
            />
          </svg>
        </a>
      )}
    </div>
  </div>
);

interface NewsGroupProps {
  label?: string;
  entries: NewsIntelItem[];
  openLinkText: string;
}

const NewsGroup: React.FC<NewsGroupProps> = ({ label, entries, openLinkText }) => {
  if (entries.length === 0) {
    return null;
  }
  return (
    <div className="space-y-3">
      {label && (
        <p className="text-xs font-medium uppercase tracking-wide text-muted-text">
          {label}
        </p>
      )}
      {entries.map((item, index) => (
        <NewsEntry key={`${item.evidenceClass ?? 'unknown'}-${item.url}-${index}`} item={item} openLinkText={openLinkText} />
      ))}
    </div>
  );
};

const groupByEvidenceClass = (
  items: NewsIntelItem[],
  evidenceClass: NewsEvidenceClass,
): NewsIntelItem[] =>
  items.filter(item => (item.evidenceClass ?? 'unknown') === evidenceClass);

interface NewsPanelProps {
  recordId: number;
  limit: number;
  language: ReportLanguage;
  labels: {
    sourceHint: string;
    adoptedGroup: string;
    supplementGroup: string;
    unknownTag: string;
  };
}

/**
 * 单条记录的资讯面板（由外层按 recordId keyed——切换报告即重挂，
 * 身份/世代/载荷一体重置；同记录重复刷新由请求世代守卫）。
 */
const NewsPanel: React.FC<NewsPanelProps> = ({ recordId, limit, language, labels }) => {
  const reportLanguage = normalizeReportLanguage(language);
  const text = getReportText(reportLanguage);
  // issue #175：请求世代守卫——同记录连续刷新时，旧请求的成功/失败/
  // 结束回调一律不得覆盖最新状态。
  const requestGenRef = useRef(0);
  const [payload, setPayload] = useState<NewsIntelResponse | null>(null);
  const [isLoading, setIsLoading] = useState(false);
  const [error, setError] = useState<ParsedApiError | null>(null);

  const fetchNews = useCallback(async () => {
    if (!recordId) return;
    const requestGen = ++requestGenRef.current;
    setIsLoading(true);
    setError(null);

    try {
      const response = await historyApi.getNews(recordId, limit);
      if (requestGen !== requestGenRef.current) return;
      setPayload(response);
    } catch (err) {
      if (requestGen !== requestGenRef.current) return;
      setError(getParsedApiError(err));
    } finally {
      if (requestGen === requestGenRef.current) {
        setIsLoading(false);
      }
    }
  }, [recordId, limit]);

  useEffect(() => {
    if (recordId) {
      fetchNews();
    }
  }, [recordId, fetchNews]);

  const items = payload?.items ?? [];
  // 分组视图：frozen 记录用分组字段（items 受 limit 截断时仍完整），
  // 否则回退平铺 items 按 evidenceClass 归组（unknown 旧外观）。
  const adoptedGroupItems = payload?.adoptedItems ?? groupByEvidenceClass(items, 'adopted');
  const supplementGroupItems =
    payload?.supplementItems ?? groupByEvidenceClass(items, 'supplement');
  const unknownItems = groupByEvidenceClass(items, 'unknown');
  const hasGrouping =
    adoptedGroupItems.length > 0 || supplementGroupItems.length > 0;
  const evidenceStatus = payload?.evidenceStatus ?? 'unknown';

  return (
    <Card variant="bordered" padding="md" className="home-panel-card">
      <DashboardPanelHeader
        eyebrow={text.newsFeed}
        title={text.relatedNews}
        actions={(
          <div className="flex items-center gap-2">
            {isLoading ? (
              <div className="home-spinner h-3.5 w-3.5 animate-spin border-2" aria-hidden="true" />
            ) : null}
            {!isLoading && evidenceStatus === 'unknown' ? (
              <span
                className="home-accent-chip px-2 py-0.5 text-xs text-muted-text"
                data-testid="news-evidence-unknown"
              >
                {labels.unknownTag}
              </span>
            ) : null}
            <button
              type="button"
              onClick={() => void fetchNews()}
              className="home-accent-link text-xs"
              aria-label={text.refresh}
            >
              {text.refresh}
            </button>
          </div>
        )}
      />
      <p className="mb-3 text-xs leading-5 text-muted-text">
        {labels.sourceHint}
      </p>

      {error && !isLoading && (
        <ApiErrorAlert
          error={error}
          actionLabel={text.retry}
          onAction={() => void fetchNews()}
          dismissLabel={text.dismiss}
        />
      )}

      {isLoading && !error && (
        <DashboardStateBlock
          compact
          loading
          title={text.loadingNews}
        />
      )}

      {!isLoading && !error && items.length === 0 && (
        <DashboardStateBlock
          compact
          title={text.noNews}
          description={text.noNewsDescription}
          icon={(
            <svg className="h-4 w-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={1.5} d="M19 14l-7-7m0 0l-7 7m7-7v18" />
            </svg>
          )}
        />
      )}

      {!isLoading && !error && items.length > 0 && (
        <div className="space-y-3 text-left">
          {hasGrouping && (
            <>
              <NewsGroup label={labels.adoptedGroup} entries={adoptedGroupItems} openLinkText={text.openLink} />
              <NewsGroup label={labels.supplementGroup} entries={supplementGroupItems} openLinkText={text.openLink} />
              <NewsGroup entries={unknownItems} openLinkText={text.openLink} />
            </>
          )}
          {!hasGrouping && (
            <NewsGroup entries={unknownItems} openLinkText={text.openLink} />
          )}
        </div>
      )}
    </Card>
  );
};

/**
 * 资讯区组件 - 终端风格。按 recordId keyed：切换报告时内面板重挂，
 * 无渲染期状态突变；卸载面板的在途回调不再写状态。
 */
export const ReportNews: React.FC<ReportNewsProps> = ({ recordId, limit = 8, language = 'zh' }) => {
  const reportLanguage = normalizeReportLanguage(language);
  const sourceText = NEWS_SOURCE_TEXT[reportLanguage];

  if (!recordId) {
    return null;
  }
  return (
    <NewsPanel
      key={recordId}
      recordId={recordId}
      limit={limit}
      language={language}
      labels={sourceText}
    />
  );
};
