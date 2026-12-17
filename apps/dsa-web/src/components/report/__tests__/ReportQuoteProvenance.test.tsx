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
});
