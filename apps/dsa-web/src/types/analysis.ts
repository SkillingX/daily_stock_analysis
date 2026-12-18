/**
 * Analysis-related type definitions.
 * Aligned with the API schema.
 */

// ============ Request Types ============

export type StockReportType = 'simple' | 'detailed' | 'full' | 'brief';
export type ReportType = StockReportType | 'market_review';
export type AnalysisPhase = 'auto' | 'premarket' | 'intraday' | 'postmarket';

export interface AnalysisRequest {
  stockCode?: string;
  stockCodes?: string[];
  reportType?: StockReportType;
  forceRefresh?: boolean;
  asyncMode?: boolean;
  analysisPhase?: AnalysisPhase;
  stockName?: string;
  originalQuery?: string;
  selectionSource?: 'manual' | 'autocomplete' | 'import' | 'image';
  notify?: boolean;
  skills?: string[];
  reportLanguage?: ReportLanguage;
}

export interface MarketReviewRequest {
  sendNotification?: boolean;
  reportLanguage?: ReportLanguage;
}

export interface MarketReviewAccepted {
  status: 'accepted';
  message: string;
  sendNotification: boolean;
  traceId?: string;
  taskId?: string;
}

// ============ Report Types ============

export type ReportLanguage = 'zh' | 'en';

export type MarketPhaseValue =
  | 'premarket'
  | 'intraday'
  | 'lunch_break'
  | 'closing_auction'
  | 'postmarket'
  | 'non_trading'
  | 'unknown';

export interface MarketPhaseSummary {
  market?: string | null;
  phase: MarketPhaseValue;
  marketLocalTime?: string | null;
  sessionDate?: string | null;
  effectiveDailyBarDate?: string | null;
  isTradingDay?: boolean | null;
  isMarketOpenNow?: boolean | null;
  isPartialBar?: boolean | null;
  minutesToOpen?: number | null;
  minutesToClose?: number | null;
  triggerSource?: string | null;
  analysisIntent?: string | null;
  warnings: string[];
}

/** Report metadata */
export interface ReportMeta {
  id?: number;  // Analysis history record ID, present for persisted reports
  queryId: string;
  stockCode: string;
  stockName: string;
  reportType: ReportType;
  reportLanguage?: ReportLanguage;
  createdAt: string;
  currentPrice?: number;
  changePct?: number;
  modelUsed?: string;  // Display-only model snapshot from persisted history; not used for runtime model selection
  marketPhaseSummary?: MarketPhaseSummary | null;
}

/** Sentiment label */
export type SentimentLabel =
  | '极度悲观'
  | '悲观'
  | '中性'
  | '乐观'
  | '极度乐观'
  | 'Very Bearish'
  | 'Bearish'
  | 'Neutral'
  | 'Bullish'
  | 'Very Bullish';

export type DecisionAction = 'buy' | 'add' | 'hold' | 'reduce' | 'sell' | 'watch' | 'avoid' | 'alert';

/** Report summary section */
export interface ReportSummary {
  analysisSummary: string;
  operationAdvice: string;
  action?: DecisionAction | null;
  actionLabel?: string | null;
  trendPrediction: string;
  sentimentScore: number;
  sentimentLabel?: SentimentLabel;
  /** 操作建议与趋势预测的原因 */
  actionReason?: string;
}

/** Strategy section */
export interface ReportStrategy {
  idealBuy?: string;
  secondaryBuy?: string;
  stopLoss?: string;
  takeProfit?: string;
}

export interface RelatedBoard {
  name: string;
  code?: string;
  type?: string;
}

export interface SectorRankingItem {
  name: string;
  changePct?: number;
}

export interface SectorRankings {
  top?: SectorRankingItem[];
  bottom?: SectorRankingItem[];
}

export interface MarketReviewPayloadSection {
  key?: string;
  title: string;
  markdown: string;
}

export interface MarketReviewIndex {
  code: string;
  name: string;
  // issue #177 复审：null 为源端未返回可核实的观察价/涨跌点（不产 0.0 占位）。
  current?: number | null;
  change?: number | null;
  // issue #177：null 为源端未提供可信涨跌幅（明确缺失），真实平盘为 0。
  changePct?: number | null;
  open?: number;
  high?: number;
  low?: number;
  volume?: number;
  amount?: number;
  amplitude?: number;
  // issue #177：逐条观测证据；来源未提供时为 null/缺省。
  observedAt?: string | null;
  observedTradeDate?: string | null;
  source?: string | null;
}

export interface MarketReviewBreadth {
  // issue #171：源端未取得的字段以 null 下发，真实零保留为 0；
  // missing 列出缺失字段名，observed* 仅在源端实际提供观测日/时点时存在。
  upCount?: number | null;
  downCount?: number | null;
  flatCount?: number | null;
  limitUpCount?: number | null;
  limitDownCount?: number | null;
  totalAmount?: number | null;
  turnoverUnit?: string;
  missing?: string[];
  // issue #171：新格式 payload 始终携带观测元数据键（值可空）；旧 payload 无键。
  observedTradeDate?: string | null;
  observedAt?: string | null;
  // issue #177 复审：键存在即分组包（显式 null 亦为分组、时间未知）；
  // 旧 #171 整包统计时钟无此键，读侧须用中性「统计」标签而非家数组组标签。
  firstObservedAt?: string | null;
  // issue #177：成交额字段组自己的观测时点（null/缺省为未知），与家数组分开呈现。
  amountObservedTradeDate?: string | null;
  amountObservedAt?: string | null;
}

export interface MarketReviewPayload {
  version?: number;
  kind?: 'market_review' | string;
  region?: string;
  language?: ReportLanguage | string;
  title?: string;
  rootTitle?: string;
  generatedAt?: string;
  date?: string;
  marketScope?: string;
  marketLight?: Record<string, unknown>;
  breadth?: MarketReviewBreadth;
  indices?: MarketReviewIndex[];
  sectors?: SectorRankings;
  news?: Array<Record<string, unknown>>;
  sections?: MarketReviewPayloadSection[];
  markets?: Record<string, MarketReviewPayload>;
  markdownReport?: string;
}

export type AnalysisContextPackBlockStatus =
  | 'available'
  | 'missing'
  | 'not_supported'
  | 'fallback'
  | 'stale'
  | 'estimated'
  | 'partial'
  | 'fetch_failed';

export interface AnalysisContextPackOverviewSubject {
  code: string;
  stockName?: string | null;
  market?: string | null;
}

export interface AnalysisContextPackOverviewBlock {
  key: string;
  label: string;
  status: AnalysisContextPackBlockStatus;
  source?: string | null;
  warnings: string[];
  missingReasons: string[];
  financialQuality?: Record<string, {
    status: 'missing' | 'unverified' | 'single_source' | 'not_comparable' | 'verified' | 'conflict';
    ruleEligible: boolean;
    source?: string | null;
    period?: string | null;
    periodBasis?: string | null;
    caliber?: string | null;
    unit?: string | null;
    currency?: string | null;
  }>;
}

export interface AnalysisContextPackOverviewCounts {
  available: number;
  missing: number;
  notSupported: number;
  fallback: number;
  stale: number;
  estimated: number;
  partial: number;
  fetchFailed: number;
}

export interface AnalysisContextPackOverviewMetadata {
  triggerSource?: string | null;
  newsResultCount?: number | null;
}

export type AnalysisContextPackDataQualityLevel = 'good' | 'usable' | 'limited' | 'poor';

export interface AnalysisContextPackOverviewDataQuality {
  overallScore?: number | null;
  level?: AnalysisContextPackDataQualityLevel | null;
  blockScores: Record<string, number>;
  limitations: string[];
}

export interface AnalysisContextPackOverview {
  packVersion: string;
  createdAt?: string | null;
  subject: AnalysisContextPackOverviewSubject;
  blocks: AnalysisContextPackOverviewBlock[];
  counts: AnalysisContextPackOverviewCounts;
  dataQuality?: AnalysisContextPackOverviewDataQuality | null;
  warnings: string[];
  metadata: AnalysisContextPackOverviewMetadata;
}

/** 单维度供应商尝试证据（issue #173 复审） */
export interface NewsOutcomeAttempt {
  provider: string;
  success: boolean;
  resultCount: number;
  errorCategory?: string | null;
}

/** 单维度新闻检索结果（issue #173） */
export interface NewsOutcomeDimension {
  dimension: string;
  provider: string;
  success: boolean;
  resultCount: number;
  /** 失败类别（稳定码，如 timeout/rate_limited/business_error）；成功为 null */
  errorCategory?: string | null;
  attempts: NewsOutcomeAttempt[];
}

/** 本次运行新闻检索结果状态（issue #173） */
export interface NewsOutcomeOverview {
  status: 'success_with_results' | 'success_empty' | 'partial_failure' | 'all_failed' | 'unavailable';
  serviceAvailable: boolean;
  attemptedDimensions: number;
  totalResults: number;
  dimensions: NewsOutcomeDimension[];
}

/** 单个已采用行情字段的来源与观测时间 */
export interface AdoptedQuoteFieldProvenance {
  source?: string | null;
  observedAt?: string | null;
  fetchedAt?: string | null;
  selectionReason?: string | null;
  isStale?: boolean | null;
}

/** 已采用行情字段溯源 */
export interface AdoptedQuoteProvenanceOverview {
  quoteSource?: string | null;
  fallbackFrom?: string | null;
  providerTimestamp?: string | null;
  fields: Record<string, AdoptedQuoteFieldProvenance>;
}

/** 按次运行/每只证券固化的报告输入状态（issue #173，version 1；旧记录为 null） */
export interface ReportRunMetadata {
  version: number;
  queryId?: string | null;
  stockCode?: string | null;
  news: NewsOutcomeOverview;
  adoptedQuoteFields?: AdoptedQuoteProvenanceOverview | null;
  generatedAt?: string | null;
}

/** Details section */
export interface ReportDetails {
  newsContent?: string;
  rawResult?: Record<string, unknown>;
  contextSnapshot?: Record<string, unknown> & { marketReviewPayload?: MarketReviewPayload };
  runMetadata?: ReportRunMetadata | null;
  analysisContextPackOverview?: AnalysisContextPackOverview | null;
  financialReport?: Record<string, unknown>;
  dividendMetrics?: Record<string, unknown>;
  belongBoards?: RelatedBoard[];
  sectorRankings?: SectorRankings;
}

/** Full analysis report */
export interface AnalysisReport {
  meta: ReportMeta;
  summary: ReportSummary;
  strategy?: ReportStrategy;
  details?: ReportDetails;
  /** 长线投研框架 - 六维评分 & 贝叶斯分析 */
  researchFramework?: ResearchFrameworkData;
  /** 贝叶斯框架 - ④贝叶斯评分表 */
  bayesianFramework?: BayesianFramework;
  /** 产业链解读 - ②产业链解读 */
  supplyChain?: SupplyChain;
  /** 长期价值与情景 - ③长期价值与情景 */
  valueScenarios?: ValueScenarios;
  /** 投资结论 - ①投资结论 */
  investmentConclusion?: InvestmentConclusion;
  /** 产业链分析（兼容旧字段） */
  supplyChainAnalysis?: SupplyChainAnalysis;
  /** 价值情景分析（兼容旧字段） */
  valueAnalysis?: ValueAnalysis;
}

// ============ Research Framework Types ============

export interface DimensionScore {
  dimension: string;
  weight: number;
  score: number;
  indicators?: Array<{
    name: string;
    score: number;
    weight: number;
    basis: string;
    summary?: string;
  }>;
}

export interface BayesianResult {
  priorP: number;
  marketImpliedP: number;
  edge: number;
  posteriorP: number;
  positionSuggestion: string;
  stopConditions?: {
    shouldStop: boolean;
    posteriorBelowPriorThreshold: boolean;
    strongNegativeEvidence: boolean;
    edgeDisappeared: boolean;
  };
}

export interface ResearchFrameworkData {
  dimensionTotal: number;
  dimensions: DimensionScore[];
  version: string;
  bayesianResult?: BayesianResult;
}

// ============ Agent Analysis Types ============

export interface ValueScenario {
  probability: number;
  valueAnchor: string;
  upsidePct?: number;
  downsidePct?: number;
  keyAssumptions?: string[];
  timeframeYears?: number;
}

export interface ValueAnalysis {
  valueHorizons?: ValueHorizons;
  scenarios?: {
    bullCase?: ValueScenario;
    baseCase?: ValueScenario;
    bearCase?: ValueScenario;
  };
  catalysts?: string[];
  risks?: string[];
  valueScore?: number;
}

export interface SupplyChainAnalysis {
  chainPosition?: string;
  chainPositionRationale?: string;
  moatType?: string;
  moatStrength?: string;
  moatRationale?: string;
  usChinaRisk?: string;
  chokepointType?: string;
  overallSupplyChainScore?: number;
  keyInsights?: string[];
  risks?: string[];
}

// ============ 五段式长线投研报告类型 ============

/** 贝叶斯框架 - ④贝叶斯评分表 */
export interface BayesianFramework {
  priorP: number;
  marketImpliedP: number;
  edge: number;
  posteriorP: number;
  positionSuggestion: string;
  evidenceLog?: EvidenceItem[];
  stopConditions?: StopConditions;
}

export interface EvidenceItem {
  evidence: string;
  strength: 'strong_pos' | 'weak_pos' | 'neutral' | 'weak_neg' | 'strong_neg';
  lr: number;
  posteriorP: number;
  date: string;
}

export interface StopConditions {
  shouldStop?: boolean;
  posteriorBelowPriorThreshold?: boolean;
  strongNegativeEvidence?: boolean;
  edgeDisappeared?: boolean;
}

/** 产业链解读 - ②产业链解读 */
export interface SupplyChain {
  chainMap?: ChainNode[];
  chokepoints?: Chokepoint[];
  companyPosition?: string;
  upstreamSuppliers?: string[];
  downstreamCustomers?: string[];
  usChinaChain?: USChinaChain;
  industryDrivers?: string[];
}

export interface ChainNode {
  level: string;
  companies?: string[];
  concentration?: string;
}

export interface Chokepoint {
  type: string;
  description: string;
  confidence?: 'high' | 'medium' | 'low';
}

export interface USChinaChain {
  role?: string;
  substitutionProgress?: string;
  sanctionRisk?: string;
  dualChainImpact?: string;
}

/** 长期价值与情景 - ③长期价值与情景 */
export interface ValueScenarios {
  industrySpace?: string;
  competitiveEvolution?: string;
  scenarios?: Scenario[];
  horizons?: ValueHorizons;
  catalysts?: string[];
  risks?: string[];
}

export interface Scenario {
  type: 'optimistic' | 'neutral' | 'pessimistic';
  probability: number;
  valueAnchor?: number | string;
  description?: string;
  upsidePct?: number;
  downsidePct?: number;
  keyAssumptions?: string[];
}

export interface ValueHorizons {
  horizon1y?: string;
  horizon3y?: string;
  horizon5y?: string;
}

/** 投资结论 - ①投资结论 */
export interface InvestmentConclusion {
  priorP?: number;
  marketImpliedP?: number;
  edge?: number;
  posteriorP?: number;
  position?: string;
  action?: '建仓' | '加仓' | '持有' | '减仓' | '止损' | '观察';
  chainPositionSummary?: string;
  valueRange1y?: string;
  valueRange3y?: string;
  valueRange5y?: string;
  rationale?: string;
  stopConditions?: StopConditions;
  buildPositionRecords?: PositionRecord[];
}

export interface PositionRecord {
  date: string;
  action: string;
  price: string;
  positionPct: number;
  priorP: number;
  edge: number;
}

// ============ Analysis Result Types ============

export type RunDiagnosticStatus = 'normal' | 'degraded' | 'failed' | 'unknown';

export type RunDiagnosticComponentStatus =
  | 'ok'
  | 'degraded'
  | 'failed'
  | 'unknown'
  | 'not_configured'
  | 'skipped';

export interface RunDiagnosticComponent {
  key: string;
  label: string;
  status: RunDiagnosticComponentStatus;
  message: string;
  details?: Record<string, unknown>;
}

export interface RunDiagnosticSummary {
  traceId?: string;
  taskId?: string;
  queryId?: string;
  stockCode?: string;
  triggerSource?: string;
  status: RunDiagnosticStatus;
  statusLabel: string;
  reason: string;
  components: Record<string, RunDiagnosticComponent>;
  copyText: string;
}

/** Sync analysis response */
export interface AnalysisResult {
  queryId: string;
  traceId?: string;
  stockCode: string;
  stockName: string;
  report: AnalysisReport;
  diagnosticSummary?: RunDiagnosticSummary;
  createdAt: string;
}

/** Async task accepted response */
export interface TaskAccepted {
  taskId: string;
  traceId?: string;
  status: 'pending' | 'processing';
  message?: string;
  analysisPhase?: AnalysisPhase;
}

export interface BatchTaskAcceptedItem {
  taskId: string;
  traceId?: string;
  stockCode: string;
  status: 'pending' | 'processing';
  message?: string;
  analysisPhase?: AnalysisPhase;
}

export interface BatchDuplicateTaskItem {
  stockCode: string;
  existingTaskId: string;
  message: string;
}

export interface BatchTaskAcceptedResponse {
  accepted: BatchTaskAcceptedItem[];
  duplicates: BatchDuplicateTaskItem[];
  message: string;
}

export type AnalyzeAsyncResponse = TaskAccepted | BatchTaskAcceptedResponse;

export type AnalyzeResponse = AnalysisResult | AnalyzeAsyncResponse;

/** Task status */
export interface TaskStatus {
  taskId: string;
  traceId?: string;
  status: 'pending' | 'processing' | 'completed' | 'failed' | 'cancel_requested' | 'cancelled';
  progress?: number;
  result?: AnalysisResult;
  marketReviewReport?: string;
  marketReviewPayload?: MarketReviewPayload;
  error?: string;
  stockName?: string;
  originalQuery?: string;
  selectionSource?: string;
  analysisPhase?: AnalysisPhase | null;
  skills?: string[];
}

/** Task details used by task list and SSE events */
export interface TaskInfo {
  taskId: string;
  traceId?: string;
  stockCode: string;
  stockName?: string;
  status: 'pending' | 'processing' | 'completed' | 'failed' | 'cancel_requested' | 'cancelled';
  progress: number;
  message?: string;
  reportType: string;
  createdAt: string;
  startedAt?: string;
  completedAt?: string;
  error?: string;
  originalQuery?: string;
  selectionSource?: string;
  analysisPhase?: AnalysisPhase;
  skills?: string[];
}

/** Task list response */
export interface TaskListResponse {
  total: number;
  pending: number;
  processing: number;
  tasks: TaskInfo[];
}

/** Duplicate task error response */
export interface DuplicateTaskError {
  error: 'duplicate_task';
  message: string;
  stockCode: string;
  existingTaskId: string;
}

// ============ History Types ============

/** History item summary */
export interface HistoryItem {
  id: number;  // Record primary key ID, always present for persisted history items
  queryId: string;  // Linked analysis query ID
  stockCode: string;
  stockName?: string;
  reportType?: ReportType;
  trendPrediction?: string;
  analysisSummary?: string;
  sentimentScore?: number;
  operationAdvice?: string;
  action?: DecisionAction | null;
  actionLabel?: string | null;
  currentPrice?: number;
  changePct?: number;
  volumeRatio?: number;
  turnoverRate?: number;
  modelUsed?: string;  // Display-only model snapshot from persisted history; runtime provider/model/base URL still come from analyzer configuration
  marketPhaseSummary?: MarketPhaseSummary | null;
  createdAt: string;
  /** issue #176：同一时刻的 UTC 锚点（naive UTC ISO）；旧记录为 null（时区未知） */
  createdAtUtc?: string | null;
  /** issue #176：Asia/Shanghai 归档日；旧记录为 null（时区未知） */
  reportDay?: string | null;
}

export type StockHistoryRange = 'all' | '30d' | '90d';

export interface StockHistoryFilters {
  range: StockHistoryRange;
  model: string;
  sort: 'desc' | 'asc';
}

/** History list response */
export interface HistoryListResponse {
  total: number;
  page: number;
  limit: number;
  items: HistoryItem[];
  /** issue #176：快照主键上界；仅首页快照分页使用 */
  watermark?: number | null;
  /** issue #176：自包含快照续页游标；整页才发，链耗尽为 null */
  nextCursor?: string | null;
  /** issue #176：快照过期或筛选漂移；客户端应重开第一页 */
  snapshotExpired?: boolean;
}

/** News item */
export type NewsEvidenceClass = 'adopted' | 'supplement' | 'unknown';

export interface NewsIntelItem {
  title: string;
  snippet: string;
  url: string;
  source?: string | null;
  publishedDate?: string | null;
  /** 证据归类：adopted=报告保存时冻结的采用版本；supplement=后补版本；unknown=归属未知 */
  evidenceClass?: NewsEvidenceClass;
}

/** News response */
export interface NewsIntelResponse {
  total: number;
  /** 兼容平铺视图（总数受 limit 约束） */
  items: NewsIntelItem[];
  /** 记录级证据状态：frozen=报告带保存时冻结证据；unknown=旧记录归属未知 */
  evidenceStatus?: 'frozen' | 'unknown';
  /** 分组视图（仅 frozen 记录提供）：items 受 limit 截断时保持完整分类内容 */
  adoptedItems?: NewsIntelItem[] | null;
  supplementItems?: NewsIntelItem[] | null;
}

/** History filter parameters */
export interface HistoryFilters {
  stockCode?: string;
  reportType?: ReportType;
  startDate?: string;
  endDate?: string;
}

/** History pagination parameters */
export interface HistoryPagination {
  page: number;
  limit: number;
}

// ============ Stock Bar Types ============

export interface StockBarItem {
  id: number;
  stockCode: string;
  stockName?: string;
  reportType?: string;
  sentimentScore?: number;
  operationAdvice?: string;
  action?: DecisionAction | null;
  actionLabel?: string | null;
  analysisCount: number;
  lastAnalysisTime?: string;
  modelUsed?: string;
  marketPhaseSummary?: MarketPhaseSummary | null;
}

export interface StockBarResponse {
  total: number;
  items: StockBarItem[];
}

// ============ Error Types ============

export interface ApiError {
  error: string;
  message: string;
  detail?: Record<string, unknown>;
}

// ============ Helper Functions ============

/** Get sentiment label by score */
export const getSentimentLabel = (score: number, language: ReportLanguage = 'zh'): SentimentLabel => {
  if (language === 'en') {
    if (score <= 20) return 'Very Bearish';
    if (score <= 40) return 'Bearish';
    if (score <= 60) return 'Neutral';
    if (score <= 80) return 'Bullish';
    return 'Very Bullish';
  }
  if (score <= 20) return '极度悲观';
  if (score <= 40) return '悲观';
  if (score <= 60) return '中性';
  if (score <= 80) return '乐观';
  return '极度乐观';
};

/** Get sentiment color by score */
export const getSentimentColor = (score: number): string => {
  if (score <= 20) return '#ef4444'; // red-500
  if (score <= 40) return '#f97316'; // orange-500
  if (score <= 60) return '#eab308'; // yellow-500
  if (score <= 80) return '#22c55e'; // green-500
  return '#10b981'; // emerald-500
};
