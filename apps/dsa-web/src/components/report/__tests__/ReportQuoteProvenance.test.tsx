import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { ReportQuoteProvenance } from '../ReportQuoteProvenance';
import { toCamelCase } from '../../../api/utils';
import type { AdoptedQuoteProvenanceOverview } from '../../../types/analysis';

// 原始 API 形状（snake_case）经真实 toCamelCase 归一后再入组件——与
// historyApi.getDetail 的深转同一路径，不复刻其行为。
function provenance(
  fields: Record<string, Record<string, unknown>>,
  overrides: Record<string, unknown> = {},
): AdoptedQuoteProvenanceOverview {
  return toCamelCase<AdoptedQuoteProvenanceOverview>({
    quote_source: 'efinance',
    fallback_from: null,
    provider_timestamp: '2026-12-17T10:00:00+00:00',
    fields,
    ...overrides,
  });
}

describe('ReportQuoteProvenance', () => {
  it('discloses the actual adopted provider per field with observation time', () => {
    render(
      <ReportQuoteProvenance
        provenance={provenance({
          price: {
            source: 'efinance',
            observed_at: '2026-12-17T10:00:00+00:00',
            fetched_at: null,
            selection_reason: 'primary',
            is_stale: false,
          },
          volume_ratio: {
            source: 'akshare_em',
            observed_at: '2026-12-17T09:59:00+00:00',
            fetched_at: null,
            selection_reason: 'quote_supplement',
            is_stale: false,
          },
        })}
        language="zh"
      />,
    );
    const line = screen.getByTestId('report-quote-provenance');
    expect(line).toBeVisible();
    expect(line.textContent).toContain('价格');
    expect(line.textContent).toContain('efinance');
    expect(line.textContent).toContain('量比');
    expect(line.textContent).toContain('akshare_em');
    expect(line.textContent).toContain('补充');
  });

  it('discloses whole-source fallback when the primary failed', () => {
    render(
      <ReportQuoteProvenance
        provenance={provenance(
          {
            price: {
              source: 'tencent',
              observed_at: null,
              fetched_at: null,
              selection_reason: 'primary',
              is_stale: null,
            },
          },
          { quote_source: 'tencent', fallback_from: 'efinance', provider_timestamp: null },
        )}
        language="zh"
      />,
    );
    const line = screen.getByTestId('report-quote-provenance');
    expect(line.textContent).toContain('主源 efinance 失败');
    expect(line.textContent).toContain('tencent');
    // 未知时间如实标注
    expect(line.textContent).toContain('观测时间未知');
  });

  it('renders nothing for legacy records without provenance', () => {
    const { container } = render(
      <ReportQuoteProvenance provenance={null} language="zh" />,
    );
    expect(container.querySelector('[data-testid="report-quote-provenance"]')).toBeNull();
  });

  it('renders nothing when no fields were adopted', () => {
    const { container } = render(
      <ReportQuoteProvenance provenance={provenance({})} language="zh" />,
    );
    expect(container.querySelector('[data-testid="report-quote-provenance"]')).toBeNull();
  });

  it('never shows a rejected volume_ratio that is absent from the payload', () => {
    render(
      <ReportQuoteProvenance
        provenance={provenance({
          price: {
            source: 'efinance',
            observed_at: null,
            fetched_at: null,
            selection_reason: 'primary',
            is_stale: null,
          },
        })}
        language="zh"
      />,
    );
    const line = screen.getByTestId('report-quote-provenance');
    expect(line.textContent).not.toContain('量比');
  });

  it('localizes for english reports', () => {
    render(
      <ReportQuoteProvenance
        provenance={provenance({
          price: {
            source: 'efinance',
            observed_at: null,
            fetched_at: null,
            selection_reason: 'primary',
            is_stale: null,
          },
        })}
        language="en"
      />,
    );
    const line = screen.getByTestId('report-quote-provenance');
    expect(line.textContent).toContain('price');
    expect(line.textContent).toContain('unknown time');
  });

  it('labels a stored UTC observation with UTC instead of trimming the offset', () => {
    render(
      <ReportQuoteProvenance
        provenance={provenance({
          price: {
            source: 'tencent',
            observed_at: '2026-12-18T03:34:56+00:00',
            fetched_at: null,
            selection_reason: 'primary',
            is_stale: false,
          },
        })}
        language="zh"
      />,
    );
    const line = screen.getByTestId('report-quote-provenance');
    // 存储时钟 + UTC 标注，不截掉偏移误读为本地时钟
    expect(line.textContent).toContain('2026-12-18 03:34 UTC');
    expect(line.textContent).not.toContain('11:34');
  });

  it('reuses a nonzero stored offset as an explicit UTC offset', () => {
    render(
      <ReportQuoteProvenance
        provenance={provenance({
          price: {
            source: 'tencent',
            observed_at: '2026-12-18T11:34:56+08:00',
            fetched_at: null,
            selection_reason: 'primary',
            is_stale: false,
          },
        })}
        language="zh"
      />,
    );
    const line = screen.getByTestId('report-quote-provenance');
    expect(line.textContent).toContain('2026-12-18 11:34 UTC+08:00');
  });

  it('reuses a valid negative stored offset as an explicit UTC offset', () => {
    render(
      <ReportQuoteProvenance
        provenance={provenance({
          price: {
            source: 'tencent',
            observed_at: '2026-12-18T03:34:56-05:30',
            fetched_at: null,
            selection_reason: 'primary',
            is_stale: false,
          },
        })}
        language="zh"
      />,
    );
    const line = screen.getByTestId('report-quote-provenance');
    expect(line.textContent).toContain('2026-12-18 03:34 UTC-05:30');
  });

  it('rejects shape-valid but calendar-invalid, time-invalid or offset-invalid observations', () => {
    // 02-30 无此日、25:99 时刻越界、偏移 +00:60 不得被归一化或当真实观测
    const invalidCases = [
      '2026-02-30T03:34:56+00:00',
      '2026-12-18T25:99:99+99:99',
      '2026-12-18T03:34:56+00:60',
    ];
    for (const observedAt of invalidCases) {
      const view = render(
        <ReportQuoteProvenance
          provenance={provenance({
            price: {
              source: 'tencent',
              observedAt,
              fetched_at: null,
              selection_reason: 'primary',
              is_stale: null,
            },
          })}
          language="zh"
        />,
      );
      const line = view.getByTestId('report-quote-provenance');
      expect(line.textContent).toContain('观测时间未知');
      expect(line.textContent).not.toContain('UTC');
      view.unmount();
    }
  });

  it('marks a timezone-less legacy observation as timezone unknown', () => {
    render(
      <ReportQuoteProvenance
        provenance={provenance({
          price: {
            source: 'tencent',
            observed_at: '2026-12-18T11:34:56',
            fetched_at: null,
            selection_reason: 'primary',
            is_stale: null,
          },
        })}
        language="zh"
      />,
    );
    const line = screen.getByTestId('report-quote-provenance');
    expect(line.textContent).toContain('2026-12-18 11:34，时区未知');
  });

  it('marks a legacy observation as timezone unknown for english reports', () => {
    render(
      <ReportQuoteProvenance
        provenance={provenance({
          price: {
            source: 'tencent',
            observed_at: '2026-12-18T11:34:56',
            fetched_at: null,
            selection_reason: 'primary',
            is_stale: null,
          },
        })}
        language="en"
      />,
    );
    const line = screen.getByTestId('report-quote-provenance');
    expect(line.textContent).toContain('2026-12-18 11:34, timezone unknown');
  });

  it('keeps a malformed observation plainly unknown', () => {
    render(
      <ReportQuoteProvenance
        provenance={provenance({
          price: {
            source: 'tencent',
            observed_at: '2026-12-18T03:34trash',
            fetched_at: null,
            selection_reason: 'primary',
            is_stale: null,
          },
        })}
        language="zh"
      />,
    );
    const line = screen.getByTestId('report-quote-provenance');
    expect(line.textContent).toContain('观测时间未知');
    expect(line.textContent).not.toContain('03:34');
  });

  it('shows user-facing labels for camelized multiword field keys in both languages', () => {
    // 真实 API 读回把动态 fields 键深度驼峰化（含数字后缀 change60D/high52W）；
    // 原始 API 形状经同一 toCamelCase 入组件后应显示用户标签而非键名直出。
    const rawFields = {
      change_pct: {
        source: 'efinance',
        observed_at: '2026-12-18T03:34:56+00:00',
        fetched_at: null,
        selection_reason: 'primary',
        is_stale: false,
      },
      turnover_rate: {
        source: 'akshare_em',
        observed_at: null,
        fetched_at: null,
        selection_reason: 'quote_supplement',
        is_stale: null,
      },
      volume_ratio: {
        source: 'akshare_em',
        observed_at: null,
        fetched_at: null,
        selection_reason: 'quote_supplement',
        is_stale: null,
      },
      pb_ratio: {
        source: 'efinance',
        observed_at: null,
        fetched_at: null,
        selection_reason: 'primary',
        is_stale: null,
      },
      circ_mv: {
        source: 'efinance',
        observed_at: null,
        fetched_at: null,
        selection_reason: 'primary',
        is_stale: null,
      },
      high_52w: {
        source: 'efinance',
        observed_at: null,
        fetched_at: null,
        selection_reason: 'primary',
        is_stale: null,
      },
    };
    const zh = render(
      <ReportQuoteProvenance provenance={provenance(rawFields)} language="zh" />,
    );
    const zhLine = zh.getByTestId('report-quote-provenance').textContent ?? '';
    for (const label of ['涨跌幅', '换手率', '量比', '市净率', '流通市值', '52周最高']) {
      expect(zhLine).toContain(label);
    }
    expect(zhLine).not.toContain('changePct');
    expect(zhLine).not.toContain('turnoverRate');
    zh.unmount();
    const en = render(
      <ReportQuoteProvenance provenance={provenance(rawFields)} language="en" />,
    );
    const enLine = en.getByTestId('report-quote-provenance').textContent ?? '';
    for (const label of ['change %', 'turnover', 'volume ratio', 'P/B', 'float cap', '52w high']) {
      expect(enLine).toContain(label);
    }
    expect(enLine).not.toContain('pbRatio');
    en.unmount();
  });
});
