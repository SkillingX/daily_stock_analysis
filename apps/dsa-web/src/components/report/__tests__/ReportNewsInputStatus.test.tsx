import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { ReportNewsInputStatus } from '../ReportNewsInputStatus';
import type { ReportRunMetadata } from '../../../types/analysis';

function metadataWithNews(
  status: ReportRunMetadata['news']['status'],
  overrides: Partial<ReportRunMetadata['news']> = {},
): ReportRunMetadata {
  return {
    version: 1,
    news: {
      status,
      serviceAvailable: status !== 'unavailable',
      attemptedDimensions: 1,
      totalResults: status === 'success_with_results' ? 3 : 0,
      dimensions: [
        {
          dimension: 'latest_news',
          provider: 'bocha',
          success: status === 'success_with_results' || status === 'success_empty',
          resultCount: status === 'success_with_results' ? 3 : 0,
          errorCategory: status === 'all_failed' ? 'timeout' : null,
          attempts: [],
        },
      ],
      ...overrides,
    },
    adoptedQuoteFields: null,
    generatedAt: '2026-12-17T00:00:00+00:00',
  };
}

describe('ReportNewsInputStatus', () => {
  it('discloses all-source failure as failed, not as empty', () => {
    render(
      <ReportNewsInputStatus news={metadataWithNews('all_failed').news} language="zh" />,
    );
    const line = screen.getByTestId('report-news-input-status');
    expect(line).toBeVisible();
    expect(line.textContent).toContain('新闻检索失败');
    expect(line.textContent).not.toContain('未命中');
  });

  it('discloses a successful empty search as zero-hit, not as failure', () => {
    render(
      <ReportNewsInputStatus news={metadataWithNews('success_empty').news} language="zh" />,
    );
    const line = screen.getByTestId('report-news-input-status');
    expect(line.textContent).toContain('未命中');
    expect(line.textContent).not.toContain('新闻检索失败');
  });

  it('lists failed dimensions for partial failure with kept results', () => {
    render(
      <ReportNewsInputStatus
        news={metadataWithNews('partial_failure', {
          totalResults: 2,
          dimensions: [
            {
              dimension: 'latest_news',
              provider: 'bocha',
              success: true,
              resultCount: 2,
              errorCategory: null,
              attempts: [],
            },
            {
              dimension: 'risk_check',
              provider: 'bocha',
              success: false,
              resultCount: 0,
              errorCategory: 'rate_limited',
              attempts: [],
            },
          ],
        }).news}
        language="zh"
      />,
    );
    const line = screen.getByTestId('report-news-input-status');
    expect(line.textContent).toContain('部分维度失败');
    expect(line.textContent).toContain('risk_check');
  });

  it('derives partial-failure disclosure from attempts when the selected response succeeded', () => {
    // 二次复审：选中响应成功（空）但存在真实失败尝试——按 attempts 披露，
    // 不产生悬空的失败标签；不含原始错误文本。
    render(
      <ReportNewsInputStatus
        news={metadataWithNews('partial_failure', {
          totalResults: 0,
          dimensions: [
            {
              dimension: 'latest_news',
              provider: 'secondary',
              success: true,
              resultCount: 0,
              errorCategory: null,
              attempts: [
                { provider: 'primary', success: false, resultCount: 0, errorCategory: 'rate_limited' },
                { provider: 'secondary', success: true, resultCount: 0, errorCategory: null },
              ],
            },
          ],
        }).news}
        language="zh"
      />,
    );
    const line = screen.getByTestId('report-news-input-status');
    expect(line.textContent).toContain('latest_news(primary)');
    expect(line.textContent).not.toContain('rate_limited');
    expect(line.textContent.trim().endsWith('失败维度')).toBe(false);
  });

  it('discloses unavailable retrieval', () => {
    render(
      <ReportNewsInputStatus news={metadataWithNews('unavailable').news} language="zh" />,
    );
    expect(screen.getByTestId('report-news-input-status').textContent).toContain(
      '检索不可用',
    );
  });

  it('renders nothing for a successful search with results', () => {
    const { container } = render(
      <ReportNewsInputStatus
        news={metadataWithNews('success_with_results').news}
        language="zh"
      />,
    );
    expect(container.querySelector('[data-testid="report-news-input-status"]')).toBeNull();
  });

  it('renders nothing for legacy records without metadata', () => {
    const { container } = render(<ReportNewsInputStatus news={undefined} language="zh" />);
    expect(container.querySelector('[data-testid="report-news-input-status"]')).toBeNull();
  });

  it('localizes the failure line for english reports', () => {
    render(
      <ReportNewsInputStatus news={metadataWithNews('all_failed').news} language="en" />,
    );
    const line = screen.getByTestId('report-news-input-status');
    expect(line.textContent).toContain('News search failed');
    expect(line.textContent).not.toContain('新闻检索失败');
  });

  it('accepts the full run metadata payload and renders its news status', () => {
    render(
      <ReportNewsInputStatus
        runMetadata={metadataWithNews('all_failed')}
        language="zh"
      />,
    );
    expect(screen.getByTestId('report-news-input-status').textContent).toContain(
      '新闻检索失败',
    );
  });
});
