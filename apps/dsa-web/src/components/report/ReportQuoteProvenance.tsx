import type React from 'react';
import type {
  AdoptedQuoteProvenanceOverview,
  ReportLanguage,
} from '../../types/analysis';
import { normalizeReportLanguage } from '../../utils/reportLanguage';

interface ReportQuoteProvenanceProps {
  provenance?: AdoptedQuoteProvenanceOverview | null;
  language?: ReportLanguage;
}

const FIELD_LABELS_ZH: Record<string, string> = {
  price: '价格',
  change_pct: '涨跌幅',
  change_amount: '涨跌额',
  volume: '成交量',
  amount: '成交额',
  volume_ratio: '量比',
  turnover_rate: '换手率',
  amplitude: '振幅',
  open_price: '开盘价',
  high: '最高价',
  low: '最低价',
  pre_close: '昨收价',
  pe_ratio: '市盈率',
  pb_ratio: '市净率',
  total_mv: '总市值',
  circ_mv: '流通市值',
  change_60d: '60日涨跌',
  high_52w: '52周最高',
  low_52w: '52周最低',
};

const FIELD_LABELS_EN: Record<string, string> = {
  price: 'price',
  change_pct: 'change %',
  change_amount: 'change',
  volume: 'volume',
  amount: 'amount',
  volume_ratio: 'volume ratio',
  turnover_rate: 'turnover',
  amplitude: 'amplitude',
  open_price: 'open',
  high: 'high',
  low: 'low',
  pre_close: 'prev close',
  pe_ratio: 'P/E',
  pb_ratio: 'P/B',
  total_mv: 'market cap',
  circ_mv: 'float cap',
  change_60d: '60d change',
  high_52w: '52w high',
  low_52w: '52w low',
};

function shortObservedTime(observedAt?: string | null): string | null {
  if (!observedAt) return null;
  return observedAt.slice(0, 16).replace('T', ' ');
}

/**
 * 已采用行情字段溯源紧凑披露（issue #173 二次复审）。
 *
 * 数据来自历史详情 `details.runMetadata.adoptedQuoteFields`（与通知/诊断/
 * 重建 Markdown 同一元数据）：逐字段实际来源与观测时间（未知如实标注），
 * 补充采纳单独标注，主源失败的整源接管在前缀披露；payload 里不存在的
 * 字段（如被 #169 拒绝的量比）自然不显示。旧记录无元数据不渲染。
 */
export const ReportQuoteProvenance: React.FC<ReportQuoteProvenanceProps> = ({
  provenance,
  language = 'zh',
}) => {
  if (!provenance) return null;
  const entries = Object.entries(provenance.fields || {});
  if (entries.length === 0) return null;

  const reportLanguage = normalizeReportLanguage(language);
  const en = reportLanguage === 'en';
  const labels = en ? FIELD_LABELS_EN : FIELD_LABELS_ZH;

  const groups = new Map<string, string[]>();
  for (const [key, record] of entries) {
    if (!record) continue;
    const label = labels[key] ?? key;
    const source = record.source || 'unknown';
    const observed = shortObservedTime(record.observedAt);
    const observedText = observed ?? (en ? 'unknown time' : '观测时间未知');
    const supplement = record.selectionReason === 'quote_supplement';
    const groupKey = `${source}|${observedText}|${supplement}`;
    const item = en
      ? `${label} ← ${source} (${observedText}${supplement ? ', supplemented' : ''})`
      : `${label} ← ${source}（${observedText}${supplement ? '，补充' : ''}）`;
    const bucket = groups.get(groupKey);
    if (bucket) bucket.push(item);
    else groups.set(groupKey, [item]);
  }

  const body = Array.from(groups.values())
    .map((items) => items.join(en ? '; ' : '；'))
    .join(en ? '; ' : '；');
  const fallbackPrefix =
    provenance.fallbackFrom && provenance.quoteSource
      ? en
        ? `primary ${provenance.fallbackFrom} failed, adopted from ${provenance.quoteSource}; `
        : `主源 ${provenance.fallbackFrom} 失败，已由 ${provenance.quoteSource} 接管；`
      : '';

  return (
    <p
      data-testid="report-quote-provenance"
      className="mb-3 px-1 text-xs leading-5 text-muted-text"
    >
      <span aria-hidden="true">🧭 </span>
      {fallbackPrefix}
      {body}
    </p>
  );
};
