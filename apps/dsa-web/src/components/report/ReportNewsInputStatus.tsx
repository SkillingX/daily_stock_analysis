import type React from 'react';
import type { NewsOutcomeOverview, ReportLanguage } from '../../types/analysis';
import type { ReportRunMetadata } from '../../types/analysis';
import { normalizeReportLanguage } from '../../utils/reportLanguage';

interface ReportNewsInputStatusProps {
  news?: NewsOutcomeOverview | null;
  /** 也可以直接传完整 runMetadata（内部读取 news） */
  runMetadata?: ReportRunMetadata | null;
  language?: ReportLanguage;
}

interface StatusText {
  failedDimensionsLabel: string;
  lines: Record<Exclude<NewsOutcomeOverview['status'], 'success_with_results'>, string>;
}

const STATUS_TEXT: Record<'zh' | 'en', StatusText> = {
  zh: {
    failedDimensionsLabel: '失败维度',
    lines: {
      success_empty: '新闻检索成功但未命中相关结果，本次分析无新闻证据',
      partial_failure: '新闻检索部分维度失败',
      all_failed: '新闻检索失败：所有维度均未成功，本次分析无新闻证据',
      unavailable: '新闻检索不可用：本次分析未执行新闻搜索，无新闻证据',
    },
  },
  en: {
    failedDimensionsLabel: 'failed dimensions',
    lines: {
      success_empty: 'News search succeeded but matched nothing; no news evidence in this analysis',
      partial_failure: 'News search partially failed',
      all_failed: 'News search failed: every dimension failed; no news evidence in this analysis',
      unavailable: 'News search unavailable: no news was retrieved for this analysis',
    },
  },
};

function failedDimensionLabels(news: NewsOutcomeOverview): string[] {
  // 失败披露从实际失败的尝试派生（复审二次意见）：部分失败下选中响应可能
  // 成功（空/命中），按选中口径列维度会得到空标签；渠道名取最后失败的尝试。
  const labels: string[] = [];
  for (const dim of news.dimensions || []) {
    if (!dim?.dimension) continue;
    const failedAttempts = (dim.attempts || []).filter((a) => !a.success);
    const provider =
      failedAttempts.length > 0
        ? failedAttempts[failedAttempts.length - 1].provider
        : !dim.success
          ? dim.provider
          : null;
    if (!provider) continue;
    labels.push(`${dim.dimension}(${provider})`);
  }
  return labels;
}

/**
 * 报告输入的新闻检索状态行（issue #173）。
 *
 * 数据来自历史详情 `details.run_metadata.news`（独立于上下文快照持久化）。
 * 全源失败与成功零命中在此视觉可区分；成功有结果与旧记录（无元数据）
 * 不渲染，保持原展示不变。后补资讯请求与文章归属归 #175，本组件不涉及。
 */
export const ReportNewsInputStatus: React.FC<ReportNewsInputStatusProps> = ({
  news,
  runMetadata,
  language = 'zh',
}) => {
  const outcome = news ?? runMetadata?.news ?? null;
  if (!outcome || !outcome.status || outcome.status === 'success_with_results') {
    return null;
  }

  const reportLanguage = normalizeReportLanguage(language);
  const text = STATUS_TEXT[reportLanguage];
  const baseLine = text.lines[outcome.status];
  const failedDims = failedDimensionLabels(outcome);
  const line =
    outcome.status === 'partial_failure'
      ? `${baseLine}：${text.failedDimensionsLabel} ${failedDims.join('、') || '—'}${
          outcome.totalResults > 0
            ? reportLanguage === 'en'
              ? ` (${outcome.totalResults} results kept)`
              : `（已取得 ${outcome.totalResults} 条结果）`
            : ''
        }`
      : baseLine;

  const toneClass =
    outcome.status === 'all_failed'
      ? 'text-danger'
      : outcome.status === 'unavailable'
        ? 'text-muted-text'
        : 'text-warning';

  return (
    <p
      data-testid="report-news-input-status"
      className={`mb-3 px-1 text-xs leading-5 ${toneClass}`}
      role="status"
    >
      <span aria-hidden="true">⚠ </span>
      {line}
    </p>
  );
};
