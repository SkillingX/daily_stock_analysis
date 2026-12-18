import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { ReportQuoteProvenance } from '../ReportQuoteProvenance';
import type { AdoptedQuoteProvenanceOverview } from '../../../types/analysis';

function provenance(
  fields: AdoptedQuoteProvenanceOverview['fields'],
  overrides: Partial<AdoptedQuoteProvenanceOverview> = {},
): AdoptedQuoteProvenanceOverview {
  return {
    quoteSource: 'efinance',
    fallbackFrom: null,
    providerTimestamp: '2026-12-17T10:00:00+00:00',
    fields,
    ...overrides,
  };
}

describe('ReportQuoteProvenance', () => {
  it('discloses the actual adopted provider per field with observation time', () => {
    render(
      <ReportQuoteProvenance
        provenance={provenance({
          price: {
            source: 'efinance',
            observedAt: '2026-12-17T10:00:00+00:00',
            fetchedAt: null,
            selectionReason: 'primary',
            isStale: false,
          },
          volume_ratio: {
            source: 'akshare_em',
            observedAt: '2026-12-17T09:59:00+00:00',
            fetchedAt: null,
            selectionReason: 'quote_supplement',
            isStale: false,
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
              observedAt: null,
              fetchedAt: null,
              selectionReason: 'primary',
              isStale: null,
            },
          },
          { quoteSource: 'tencent', fallbackFrom: 'efinance', providerTimestamp: null },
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
            observedAt: null,
            fetchedAt: null,
            selectionReason: 'primary',
            isStale: null,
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
            observedAt: null,
            fetchedAt: null,
            selectionReason: 'primary',
            isStale: null,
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
            observedAt: '2026-12-18T03:34:56+00:00',
            fetchedAt: null,
            selectionReason: 'primary',
            isStale: false,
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
            observedAt: '2026-12-18T11:34:56+08:00',
            fetchedAt: null,
            selectionReason: 'primary',
            isStale: false,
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
            observedAt: '2026-12-18T03:34:56-05:30',
            fetchedAt: null,
            selectionReason: 'primary',
            isStale: false,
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
              fetchedAt: null,
              selectionReason: 'primary',
              isStale: null,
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
            observedAt: '2026-12-18T11:34:56',
            fetchedAt: null,
            selectionReason: 'primary',
            isStale: null,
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
            observedAt: '2026-12-18T11:34:56',
            fetchedAt: null,
            selectionReason: 'primary',
            isStale: null,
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
            observedAt: '2026-12-18T03:34trash',
            fetchedAt: null,
            selectionReason: 'primary',
            isStale: null,
          },
        })}
        language="zh"
      />,
    );
    const line = screen.getByTestId('report-quote-provenance');
    expect(line.textContent).toContain('观测时间未知');
    expect(line.textContent).not.toContain('03:34');
  });
});
