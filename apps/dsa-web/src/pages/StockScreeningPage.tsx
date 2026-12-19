import type React from 'react';
import { Fragment, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Activity,
  Bookmark,
  Building2,
  CheckCircle2,
  ChevronDown,
  CircleAlert,
  Clock3,
  Droplet,
  Factory,
  Flame,
  Gem,
  Landmark,
  Pickaxe,
  Plane,
  Play,
  PlusCircle,
  RefreshCw,
  Search,
  Shield,
  SlidersHorizontal,
  Stethoscope,
  Trees,
  Utensils,
  Wrench,
} from 'lucide-react';
import { useNavigate } from 'react-router-dom';
import {
  alphasiftApi,
  type AlphaSiftCandidate,
  type AlphaSiftHotspotDetail,
  type AlphaSiftHotspot,
  type AlphaSiftHotspotsResponse,
  type AlphaSiftScreenResponse,
  type AlphaSiftScreenTaskStatus,
  type AlphaSiftStatus,
  type AlphaSiftStrategy,
  type BuiltinScreeningStatusBlock,
  type PromotionAction,
  type AlphaSiftPromotionResponse,
  type ScreeningEngine,
} from '../api/alphasift';
import { formatParsedApiError, getParsedApiError, toApiErrorMessage, type ParsedApiError } from '../api/error';
import { AppPage, Button, InlineAlert } from '../components/common';

const MARKETS = [{ id: 'cn', label: 'A 股' }];
// 晋升单请求上限与后端分析准入一致（50 distinct 规范码）。
const PROMOTION_MAX_CODES = 50;

const BUILTIN_STRATEGY: AlphaSiftStrategy = {
  id: 'dual_low',
  name: '双低选股（内置）',
  description: '低 PE + 低 PB 估值筛选，叠加当日活跃度与形态确认；确定性规则评分，零模型调用。',
  category: 'value',
  version: '1.2',
  market: 'cn',
};
const SCREEN_TASK_STORAGE_KEY = 'dsa.alphasift.activeScreenTask.v1';
const SCREEN_TASK_POLL_INTERVAL_MS = 2000;

type PersistedScreenTask = {
  taskId: string;
  market: string;
  strategy: string;
  maxResults: number;
  engine?: ScreeningEngine;
};

const readPersistedScreenTask = (): PersistedScreenTask | null => {
  if (typeof window === 'undefined') {
    return null;
  }
  try {
    const raw = window.sessionStorage.getItem(SCREEN_TASK_STORAGE_KEY);
    if (!raw) {
      return null;
    }
    const parsed = JSON.parse(raw) as Partial<PersistedScreenTask>;
    if (typeof parsed.taskId !== 'string' || !parsed.taskId.trim()) {
      return null;
    }
    const restoredMaxResults = Number(parsed.maxResults);
    return {
      taskId: parsed.taskId,
      market: typeof parsed.market === 'string' && parsed.market.trim() ? parsed.market : 'cn',
      strategy: typeof parsed.strategy === 'string' && parsed.strategy.trim() ? parsed.strategy : 'dual_low',
      maxResults: Number.isFinite(restoredMaxResults) ? Math.min(100, Math.max(1, restoredMaxResults)) : 3,
      engine: parsed.engine === 'builtin' ? 'builtin' : 'external',
    };
  } catch {
    return null;
  }
};

const persistScreenTask = (task: PersistedScreenTask) => {
  try {
    window.sessionStorage.setItem(SCREEN_TASK_STORAGE_KEY, JSON.stringify(task));
  } catch {
    // Session storage is best-effort; polling still works while the page stays mounted.
  }
};

const clearPersistedScreenTask = () => {
  try {
    window.sessionStorage.removeItem(SCREEN_TASK_STORAGE_KEY);
  } catch {
    // Ignore storage cleanup failures.
  }
};

const isUnrecoverableScreenTaskError = (error: ParsedApiError) =>
  error.title === '选股任务不可恢复';

const formatScore = (score: AlphaSiftCandidate['score']) => {
  if (score == null || Number.isNaN(Number(score))) {
    return '-';
  }
  return Number(score).toFixed(2);
};

const formatNumber = (value: unknown, digits = 2) => {
  if (value == null || value === '' || Number.isNaN(Number(value))) {
    return '-';
  }
  return Number(value).toFixed(digits);
};

const formatAmount = (value: unknown) => {
  if (value == null || value === '' || Number.isNaN(Number(value))) {
    return '-';
  }
  const amount = Number(value);
  if (Math.abs(amount) >= 100_000_000) {
    return `${(amount / 100_000_000).toFixed(2)} 亿`;
  }
  if (Math.abs(amount) >= 10_000) {
    return `${(amount / 10_000).toFixed(2)} 万`;
  }
  return amount.toFixed(2);
};

const formatPercent = (value: unknown) => {
  if (value == null || value === '' || Number.isNaN(Number(value))) {
    return '-';
  }
  return `${(Number(value) * 100).toFixed(0)}%`;
};

const getCandidateReason = (item: AlphaSiftCandidate) => {
  if (item.reason) {
    return item.reason;
  }
  const summaries = item.postAnalysisSummaries || {};
  const summary = Object.values(summaries).find((value) => typeof value === 'string' && value.trim());
  if (typeof summary === 'string') {
    return summary;
  }
  return '候选未附文字摘要，请查看下方因子与风险披露。';
};

const getSignal = (item: AlphaSiftCandidate) => {
  const raw = item.raw || {};
  const rawSignal = raw.action ?? raw.signal ?? raw.recommendation;
  return typeof rawSignal === 'string' && rawSignal.trim() ? rawSignal : '观察';
};

const getFactorEntries = (item: AlphaSiftCandidate) =>
  Object.entries(item.factorScores || {})
    .filter(([, value]) => typeof value === 'number')
    .sort((a, b) => Number(b[1]) - Number(a[1]))
    .slice(0, 6);

const toMessageList = (values: string[] | undefined) =>
  Array.isArray(values) ? values.map((value) => String(value).trim()).filter(Boolean) : [];

const KNOWN_SNAPSHOT_SOURCES = new Set(['tushare', 'efinance', 'akshare_em', 'em_datacenter', 'baostock', 'eastmoney_clist']);
const MAX_MESSAGE_DETAIL_LENGTH = 96;

const truncateMessageDetail = (value: string, maxLength = MAX_MESSAGE_DETAIL_LENGTH) => {
  const text = value.replace(/\s+/g, ' ').trim();
  if (text.length <= maxLength) {
    return text;
  }
  return `${text.slice(0, maxLength - 1)}…`;
};

const summarizeAlphaSiftDiagnostic = (detail: string) => {
  if (/trade_cal returned no open trading days/i.test(detail)) {
    return '交易日历暂无可用开市日';
  }
  if (/too many requests|rate limit|http\s*429/i.test(detail)) {
    return '请求过于频繁';
  }
  if (/403 forbidden|forbidden|access denied/i.test(detail)) {
    return '访问被拒绝';
  }
  if (/timeout|timed out/i.test(detail)) {
    return '请求超时';
  }
  if (/RemoteDisconnected|Connection aborted|ProtocolError|ConnectionPool|Max retries exceeded|ProxyError|NameResolutionError/i.test(detail)) {
    return '网络连接中断';
  }
  if (/missing .*api key|GEMINI_API_KEY|GOOGLE_API_KEY|gemini_api_key/i.test(detail)) {
    return '缺少可用 LLM API Key';
  }
  if (/returned no data|empty/i.test(detail)) {
    return '未返回可用数据';
  }

  const withoutUrl = detail
    .replace(/https?:\/\/\S+/gi, 'URL')
    .replace(/\bwith url:\s*\S+/gi, 'with url: URL')
    .replace(/\burl:\s*\S+/gi, 'url: URL');
  return truncateMessageDetail(withoutUrl);
};

const parseSourceDiagnostic = (value: string) => {
  const match = value.match(/^([a-zA-Z0-9_-]+)\s*[:：]\s*(.+)$/);
  if (!match) {
    return null;
  }
  return {
    source: match[1],
    detail: match[2],
  };
};

const normalizeScreenMessageKey = (value: string) => {
  const formatted = formatScreenMessage(value);
  return formatted ? formatted.trim().toLowerCase() : value.trim().toLowerCase();
};

const formatScreenMessage = (value: string) => {
  if (/^DSA provider context applied \d+ of \d+ candidates/i.test(value)) {
    return '';
  }
  if (/^LLM ranking failed/i.test(value)) {
    return `LLM 重排失败：${summarizeAlphaSiftDiagnostic(value)}，已回退到本地因子评分。`;
  }

  const snapshotFallback = value.match(/^Snapshot source fallback:\s*(.+)$/i);
  if (snapshotFallback) {
    const parsed = parseSourceDiagnostic(snapshotFallback[1]);
    if (parsed) {
      return `数据源降级：${parsed.source}（${summarizeAlphaSiftDiagnostic(parsed.detail)}）`;
    }
    return `数据源降级：${summarizeAlphaSiftDiagnostic(snapshotFallback[1])}`;
  }

  const parsed = parseSourceDiagnostic(value);
  if (parsed && KNOWN_SNAPSHOT_SOURCES.has(parsed.source.toLowerCase())) {
    return `数据源降级：${parsed.source}（${summarizeAlphaSiftDiagnostic(parsed.detail)}）`;
  }
  return truncateMessageDetail(value);
};

const getScreenMessages = (meta: AlphaSiftScreenResponse | null) => {
  if (!meta) {
    return [];
  }
  const messages: string[] = [];
  const seen = new Set<string>();
  [...toMessageList(meta.warnings), ...toMessageList(meta.sourceErrors), ...toMessageList(meta.llmParseErrors)].forEach(
    (value) => {
      const key = normalizeScreenMessageKey(value);
      if (seen.has(key)) {
        return;
      }
      const message = formatScreenMessage(value);
      if (!message) {
        return;
      }
      seen.add(key);
      messages.push(message);
    },
  );
  return messages;
};

const isRunningScreenTask = (status: string | undefined | null) => status === 'pending' || status === 'processing';

const formatScreenTaskFailure = (value: string | null | undefined) => {
  const text = String(value || '').trim();
  if (!text) {
    return '选股任务失败，请稍后重试。';
  }
  return `选股任务失败：${summarizeAlphaSiftDiagnostic(text)}`;
};

const ALPHASIFT_HOTSPOT_NO_CACHE_HINT = 'No cached AlphaSift hotspot snapshot. Click refresh to fetch live hotspots.';
const ALPHASIFT_HOTSPOT_UNAVAILABLE_CODE = 'eastmoney_hotspot_unavailable';

const formatHotspotEmptyMessage = (result: AlphaSiftHotspotsResponse) => {
  const message = String(result.message || '').trim();
  const sourceErrors = result.sourceErrors || [];
  if (message && sourceErrors.includes(ALPHASIFT_HOTSPOT_UNAVAILABLE_CODE)) {
    return message;
  }
  if (message === ALPHASIFT_HOTSPOT_NO_CACHE_HINT) {
    return '暂无缓存热点题材，展开后可点击刷新拉取实时数据。';
  }
  const sourceError = sourceErrors[0];
  if (sourceError) {
    return `热点题材暂未返回数据：${summarizeAlphaSiftDiagnostic(sourceError)}`;
  }
  return '热点题材暂未返回数据';
};

const ScreenAlertMessage: React.FC<{ messages: string[] }> = ({ messages }) => {
  if (messages.length <= 1) {
    return <span>{messages[0]}</span>;
  }
  return (
    <ul className="list-disc space-y-1 pl-4">
      {messages.map((message) => (
        <li key={message}>{message}</li>
      ))}
    </ul>
  );
};

const hasLlmInsight = (item: AlphaSiftCandidate) =>
  Boolean(
    item.llmThesis ||
      item.llmSector ||
      item.llmTheme ||
      item.llmConfidence != null ||
      item.llmWatchItems?.length ||
      item.llmCatalysts?.length,
  );

const getRouteTimeLabel = (item: AlphaSiftHotspotDetail['route'][number]) => {
  const rawTime = item.publishedAt || item.date || item.time || '';
  if (!rawTime) {
    return item.source || '待确认';
  }
  if (/^\d{4}-\d{2}-\d{2}$/.test(rawTime)) {
    return rawTime;
  }
  const parsed = new Date(rawTime);
  if (!Number.isNaN(parsed.getTime())) {
    return parsed.toLocaleString('zh-CN', {
      month: '2-digit',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
      hour12: false,
    });
  }
  return rawTime;
};

const getHotspotRouteItems = (detail: AlphaSiftHotspotDetail) => {
  const route = detail.route || [];
  if (route.length > 0) {
    return route;
  }
  return detail.timeline || [];
};

const formatHotspotMetric = (value: unknown, digits = 1) => {
  const formatted = formatNumber(value, digits);
  return formatted === '-' ? '观察中' : formatted;
};

const getHotspotLeadersText = (item: AlphaSiftHotspot) => {
  const leaders = (item.leaders || []).map((value) => String(value).trim()).filter(Boolean);
  if (leaders.length > 0) {
    return leaders.slice(0, 2).join('、');
  }
  return '观察中';
};

const getHotspotSampleText = (item: AlphaSiftHotspot) => {
  if (item.sampleStockCount == null || Number.isNaN(Number(item.sampleStockCount))) {
    return '活跃股观察中';
  }
  return `覆盖 ${item.sampleStockCount} 股`;
};

const formatStockChangeText = (value: unknown) => {
  const formatted = formatNumber(value);
  return formatted === '-' ? '行情待取' : `${formatted}%`;
};

const formatHotspotUpdatedAt = (value: string | null) => {
  if (!value) {
    return '待刷新';
  }
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) {
    return value;
  }
  return parsed.toLocaleString('zh-CN', {
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hour12: false,
  });
};

const getHotspotStrength = (item: AlphaSiftHotspot, index: number) => {
  const heat = Number(item.heatScore ?? 0);
  const changePct = Number(item.changePct ?? 0);
  if (index === 0 || heat >= 90 || changePct >= 8) {
    return { label: '强势领先', className: 'bg-red-500/10 text-red-500' };
  }
  if (heat >= 80 || changePct >= 5) {
    return { label: '强势', className: 'bg-blue-500/10 text-blue-500' };
  }
  return { label: '较强', className: 'bg-cyan/10 text-cyan' };
};

const HOTSPOT_ICON_RULES: Array<{
  pattern: RegExp;
  icon: React.ComponentType<{ className?: string }>;
  className: string;
}> = [
  { pattern: /金|银|铜|铝|铅|锌|钼|钴|镍|贵金属|矿|有色/, icon: Pickaxe, className: 'bg-orange-500/10 text-orange-500' },
  { pattern: /黄金|珠宝/, icon: Gem, className: 'bg-amber-500/10 text-amber-500' },
  { pattern: /油|气|能源|煤/, icon: Droplet, className: 'bg-yellow-700/10 text-yellow-700' },
  { pattern: /金融|券商|银行|保险|资本/, icon: Landmark, className: 'bg-orange-500/10 text-orange-500' },
  { pattern: /航空|机场|航天|运输/, icon: Plane, className: 'bg-blue-500/10 text-blue-500' },
  { pattern: /林业|农业|种植/, icon: Trees, className: 'bg-emerald-500/10 text-emerald-500' },
  { pattern: /医疗|诊断|卫生|医药/, icon: Stethoscope, className: 'bg-teal-500/10 text-teal-500' },
  { pattern: /食品|餐饮|酒/, icon: Utensils, className: 'bg-violet-500/10 text-violet-500' },
  { pattern: /工业|制造|修理|机械|设备/, icon: Wrench, className: 'bg-blue-500/10 text-blue-500' },
  { pattern: /租赁|地产|建筑/, icon: Building2, className: 'bg-emerald-500/10 text-emerald-500' },
  { pattern: /电|芯片|算力|AI|机器人/, icon: Factory, className: 'bg-indigo-500/10 text-indigo-500' },
  { pattern: /保险|安全/, icon: Shield, className: 'bg-blue-500/10 text-blue-500' },
];

const getHotspotIcon = (topic: string) => {
  const match = HOTSPOT_ICON_RULES.find((rule) => rule.pattern.test(topic));
  return match || { icon: Activity, className: 'bg-cyan/10 text-cyan' };
};

const MiniSparkline: React.FC<{ score?: number | null; selected?: boolean }> = ({ score, selected }) => {
  const normalizedScore = Number.isFinite(Number(score)) ? Math.max(0, Math.min(100, Number(score))) : 65;
  const lift = Math.max(0, Math.min(16, normalizedScore / 7));
  const path = `M2 35 C12 ${32 - lift / 4}, 16 ${34 - lift / 2}, 24 ${28 - lift / 3} S38 ${29 - lift}, 46 ${23 - lift / 2} S62 ${24 - lift}, 72 ${16 - lift / 3} S86 ${15 - lift}, 94 ${7}`;
  return (
    <svg className="h-8 w-20" viewBox="0 0 96 40" aria-hidden="true">
      <path d={`${path} L94 40 L2 40 Z`} fill={selected ? 'rgba(249,115,22,0.14)' : 'rgba(59,130,246,0.12)'} />
      <path d={path} fill="none" stroke={selected ? '#f97316' : '#3b82f6'} strokeLinecap="round" strokeWidth="2" />
    </svg>
  );
};

const StockScreeningPage: React.FC = () => {
  const navigate = useNavigate();
  const [restoredTask] = useState<PersistedScreenTask | null>(() => readPersistedScreenTask());
  const [enabled, setEnabled] = useState(false);
  const [available, setAvailable] = useState(false);
  const [market, setMarket] = useState(restoredTask?.market || 'cn');
  const [strategy, setStrategy] = useState(restoredTask?.strategy || 'dual_low');
  const [strategies, setStrategies] = useState<AlphaSiftStrategy[]>([]);
  const [screeningEngine, setScreeningEngine] = useState<ScreeningEngine>(
    restoredTask?.engine || 'external',
  );
  const [engineSource, setEngineSource] = useState<string>('');
  const [builtinStatus, setBuiltinStatus] = useState<BuiltinScreeningStatusBlock | null>(null);
  const [maxResults, setMaxResults] = useState(restoredTask?.maxResults || 3);
  // #187 模型重排逐请求显式 opt-in（仅内置引擎；默认关，不发模型请求）。
  const [enableModelRerank, setEnableModelRerank] = useState(false);
  const [candidates, setCandidates] = useState<AlphaSiftCandidate[]>([]);
  const [hotspots, setHotspots] = useState<AlphaSiftHotspot[]>([]);
  const [hotspotsUpdatedAt, setHotspotsUpdatedAt] = useState<string | null>(null);
  const [hotspotsExpanded, setHotspotsExpanded] = useState(false);
  const [selectedHotspotTopic, setSelectedHotspotTopic] = useState<string | null>(null);
  const selectedHotspotTopicRef = useRef<string | null>(null);
  const hotspotDetailRequestIdRef = useRef(0);
  const hotspotDetailsByTopicRef = useRef<Record<string, AlphaSiftHotspotDetail>>({});
  const [hotspotDetail, setHotspotDetail] = useState<AlphaSiftHotspotDetail | null>(null);
  const [loadingHotspotDetail, setLoadingHotspotDetail] = useState(false);
  const [hotspotDetailError, setHotspotDetailError] = useState('');
  const [loadingHotspots, setLoadingHotspots] = useState(false);
  const [hotspotError, setHotspotError] = useState('');
  const [screenMeta, setScreenMeta] = useState<AlphaSiftScreenResponse | null>(null);
  const [expandedCode, setExpandedCode] = useState<string | null>(null);
  const [selectedCandidateCodes, setSelectedCandidateCodes] = useState<string[]>([]);
  const [promotionBusy, setPromotionBusy] = useState(false);
  const [promotionNotice, setPromotionNotice] = useState<AlphaSiftPromotionResponse | null>(null);
  const [promotionError, setPromotionError] = useState('');
  const [loading, setLoading] = useState(Boolean(restoredTask?.taskId));
  const [enabling, setEnabling] = useState(false);
  const [loadingStrategies, setLoadingStrategies] = useState(false);
  const [error, setError] = useState('');
  const [strategyLoadError, setStrategyLoadError] = useState('');
  const [activeTaskId, setActiveTaskId] = useState<string | null>(restoredTask?.taskId ?? null);
  const [taskProgress, setTaskProgress] = useState(restoredTask?.taskId ? 10 : 0);
  const [taskMessage, setTaskMessage] = useState(restoredTask?.taskId ? '正在恢复选股任务状态...' : '');

  const selectedStrategy = useMemo(
    () =>
      strategies.find((item) => item.id === strategy) ||
      (screeningEngine === 'builtin' ? BUILTIN_STRATEGY : undefined),
    [screeningEngine, strategies, strategy],
  );
  const selectedStrategyTitle = selectedStrategy?.name || selectedStrategy?.title || '自定义策略';
  const selectedStrategyTag = selectedStrategy?.category || selectedStrategy?.tag || selectedStrategy?.tags?.[0] || '自定义';
  const displayedStrategy = selectedStrategy ? selectedStrategyTitle : `自定义策略 (${strategy})`;
  // 结果标题反映已完成任务/结果的策略身份（而非表单当前值）。
  const resultStrategy = useMemo(() => {
    const resultStrategyId = screenMeta?.strategy;
    if (!resultStrategyId) {
      return displayedStrategy;
    }
    return (
      strategies.find((item) => item.id === resultStrategyId)?.name ||
      strategies.find((item) => item.id === resultStrategyId)?.title ||
      resultStrategyId
    );
  }, [displayedStrategy, screenMeta?.strategy, strategies]);
  const builtinEnabled = Boolean(builtinStatus?.enabled);
  const isBuiltinRun = screeningEngine === 'builtin';
  // 聚合可用性（状态指示与热点控件共用）：外部 enabled+available 或内置
  // 生效（显式开关/兼容回退）任一成立即可用；builtin-only 部署（外部
  // 适配层缺失或 flag-only）不因此禁用热点展开/刷新与状态点。
  const screeningAvailable = (enabled && available) || builtinEnabled;
  // 外部引擎可运行能力（submit 与选择器共用同一判定）：旧配置显式开启
  // 且外部适配层真实可用。兼容回退（engineSource=alphasift_builtin_compat
  // 会把 available 合成为 true）与 flag-only（enabled=false，即使适配层
  // 已装）都以 engine=external 被服务端 424 拒绝，故一并排除。
  const externalRunnable =
    enabled && available && engineSource !== 'alphasift_builtin_compat';
  const externalUnavailableForSelection = !externalRunnable;
  const screenMessages = useMemo(() => getScreenMessages(screenMeta), [screenMeta]);
  const builtinDegradations = useMemo(
    () => (screenMeta?.degradation || []).map((value) => String(value || '').trim()).filter(Boolean),
    [screenMeta],
  );
  const llmDegraded = !isBuiltinRun && screenMeta?.llmRanked === false;
  const alertMessages = isBuiltinRun
    ? [...screenMessages, ...builtinDegradations]
    : llmDegraded
      ? screenMessages.length > 0
        ? screenMessages
        : ['LLM 重排未完成或未返回判断，当前候选来自 AlphaSift 本地因子评分。']
      : screenMessages;
  const canRunScreening = isBuiltinRun ? builtinEnabled : externalRunnable;
  const statusText = screeningAvailable ? '选股已开启' : '选股未开启';

  const applyScreenResult = useCallback((result: AlphaSiftScreenResponse) => {
    const nextCandidates = result.candidates || [];
    setScreenMeta(result);
    // 任务结果的 engine 是既成事实的权威披露：恢复中的任务不受页面
    // 挂载时的 profile 状态默认影响。
    if (result.engine === 'builtin' || result.engine === 'external') {
      setScreeningEngine(result.engine);
    }
    setCandidates(nextCandidates);
    setExpandedCode(nextCandidates[0]?.code ?? null);
    setSelectedCandidateCodes([]);
    setPromotionNotice(null);
    setPromotionError('');
  }, []);

  const clearScreeningResults = () => {
    setCandidates([]);
    setScreenMeta(null);
    setExpandedCode(null);
    setSelectedCandidateCodes([]);
    setPromotionNotice(null);
    setPromotionError('');
  };

  // 晋升只对「已持久化的内置 run + 显式开启内置引擎」有意义：旧配置兼容
  // 回退只授权筛选与历史读取，不自动开放自选/分析写操作（服务端晋升
  // 门保持严格 SCREENING_BUILTIN_ENABLED）；外部引擎候选没有服务端 run
  // 身份，不显示选择列与晋升操作（资格由服务端按存储的 run 候选校验）。
  const builtinExplicitlyEnabled = engineSource === 'screening_builtin_enabled';
  const promotableRunId =
    isBuiltinRun && builtinExplicitlyEnabled && screenMeta?.persisted && screenMeta.runId
      ? screenMeta.runId
      : null;
  const latestRunIdRef = useRef<string | null>(null);
  useEffect(() => {
    latestRunIdRef.current = screenMeta?.runId ?? null;
  }, [screenMeta?.runId]);
  const selectedCandidateSet = useMemo(
    () => new Set(selectedCandidateCodes),
    [selectedCandidateCodes],
  );
  // 晋升单请求上限与后端准入一致（50）；全选在超过时截断，避免不透明 422。
  const allSelectableSelected =
    selectedCandidateCodes.length > 0 &&
    candidates.slice(0, PROMOTION_MAX_CODES).every((item) => selectedCandidateSet.has(item.code));
  const selectionTruncated = candidates.length > PROMOTION_MAX_CODES;

  const toggleCandidateSelection = (code: string) => {
    setSelectedCandidateCodes((previous) => {
      if (previous.includes(code)) {
        return previous.filter((value) => value !== code);
      }
      return candidates
        .filter((item) => previous.includes(item.code) || item.code === code)
        .map((item) => item.code);
    });
  };

  const toggleAllCandidateSelection = () => {
    setSelectedCandidateCodes(
      allSelectableSelected ? [] : candidates.slice(0, PROMOTION_MAX_CODES).map((item) => item.code),
    );
  };

  const handlePromote = async (action: PromotionAction) => {
    if (!promotableRunId || selectedCandidateCodes.length === 0) {
      return;
    }
    const requestRunId = promotableRunId;
    setPromotionBusy(true);
    setPromotionError('');
    try {
      const outcome = await alphasiftApi.promoteCandidates({
        runId: requestRunId,
        action,
        codes: selectedCandidateCodes,
      });
      // 新的筛选运行已替换当前结果时丢弃过期晋升反馈，避免旧操作的
      // 响应覆盖新 run 的状态。
      if (latestRunIdRef.current === requestRunId) {
        setPromotionNotice(outcome);
        setSelectedCandidateCodes([]);
      }
    } catch (promotionFailure: unknown) {
      if (latestRunIdRef.current === requestRunId) {
        setPromotionError(formatParsedApiError(getParsedApiError(promotionFailure)));
      }
    } finally {
      setPromotionBusy(false);
    }
  };

  const loadHotspotDetail = useCallback(async (topic: string, options: { refresh?: boolean } = {}) => {
    if (!topic) {
      return;
    }
    const cachedDetail = !options.refresh ? hotspotDetailsByTopicRef.current[topic] : null;
    if (cachedDetail) {
      setHotspotDetail(cachedDetail);
      setHotspotDetailError('');
      setLoadingHotspotDetail(false);
      return;
    }
    const requestId = hotspotDetailRequestIdRef.current + 1;
    hotspotDetailRequestIdRef.current = requestId;
    const isCurrentRequest = () => hotspotDetailRequestIdRef.current === requestId;
    const canApplyRequest = () => isCurrentRequest() && selectedHotspotTopicRef.current === topic;
    setLoadingHotspotDetail(true);
    setHotspotDetail((currentDetail) => (currentDetail?.topic === topic ? currentDetail : null));
    setHotspotDetailError('');
    try {
      const detail = await alphasiftApi.getHotspotDetail({ topic, provider: 'akshare', refresh: options.refresh ?? false });
      if (!canApplyRequest()) {
        return;
      }
      hotspotDetailsByTopicRef.current = {
        ...hotspotDetailsByTopicRef.current,
        [topic]: detail,
      };
      setHotspotDetail(detail);
    } catch (err) {
      if (!canApplyRequest()) {
        return;
      }
      setHotspotDetail(null);
      setHotspotDetailError(toApiErrorMessage(err, '热点题材详情加载失败，请稍后重试。'));
    } finally {
      if (isCurrentRequest()) {
        setLoadingHotspotDetail(false);
      }
    }
  }, []);

  const strategiesRequestIdRef = useRef(0);
  const loadStrategies = useCallback(async (engine?: ScreeningEngine) => {
    // 目录请求与引擎切换绑定：过期响应不覆盖当前选择（防竞态）。
    const requestId = strategiesRequestIdRef.current + 1;
    strategiesRequestIdRef.current = requestId;
    const isCurrent = () => strategiesRequestIdRef.current === requestId;
    setLoadingStrategies(true);
    try {
      setStrategyLoadError('');
      const result = await alphasiftApi.getStrategies(engine ? { engine } : {});
      if (!isCurrent()) {
        return;
      }
      const loadedStrategies = result.strategies || [];
      setStrategies(loadedStrategies);
      if (loadedStrategies.length > 0) {
        setStrategy((currentStrategy) =>
          // 恢复中的活动任务保留其自定义策略身份（不在新目录时不清除）；
          // 常规路径下不在目录的选择回落到目录第一项。
          restoredTask?.taskId && currentStrategy === restoredTask.strategy
            ? currentStrategy
            : loadedStrategies.some((item) => item.id === currentStrategy)
              ? currentStrategy
              : loadedStrategies[0].id,
        );
      }
    } catch (err) {
      if (!isCurrent()) {
        return;
      }
      setStrategies([]);
      setStrategyLoadError(err instanceof Error ? err.message : 'AlphaSift 策略列表加载失败');
    } finally {
      if (isCurrent()) {
        setLoadingStrategies(false);
      }
    }
  }, [restoredTask?.taskId, restoredTask?.strategy]);

  const loadHotspots = useCallback(async (refresh = false) => {
    setLoadingHotspots(true);
    setHotspotError('');
    try {
      const result = await alphasiftApi.getHotspots({ provider: 'akshare', top: 12, refresh });
      const nextHotspots = result.hotspots || [];
      const nextDetails = result.details || {};
      hotspotDetailsByTopicRef.current = {
        ...hotspotDetailsByTopicRef.current,
        ...nextDetails,
      };
      const currentTopic = selectedHotspotTopicRef.current;
      const retainedTopic = Boolean(currentTopic && nextHotspots.some((item) => item.topic === currentTopic));
      const nextTopic = retainedTopic ? currentTopic : null;
      setHotspots(nextHotspots);
      setHotspotsUpdatedAt(result.cachedAt || (nextHotspots.length > 0 ? new Date().toISOString() : null));
      setSelectedHotspotTopic(nextTopic);
      selectedHotspotTopicRef.current = nextTopic;
      if (nextTopic && nextDetails[nextTopic]) {
        setHotspotDetail(nextDetails[nextTopic]);
        setLoadingHotspotDetail(false);
      } else if (retainedTopic && refresh && nextTopic) {
        void loadHotspotDetail(nextTopic, { refresh: true });
      } else if (!retainedTopic) {
        setHotspotDetail(null);
      }
      setHotspotDetailError('');
      if (nextHotspots.length === 0) {
        setHotspotError(formatHotspotEmptyMessage(result));
      }
    } catch (err) {
      setHotspotError(toApiErrorMessage(err, '热点题材加载失败，请稍后重试。'));
    } finally {
      setLoadingHotspots(false);
    }
  }, [loadHotspotDetail]);

  const handleHotspotSelect = useCallback((topic: string) => {
    selectedHotspotTopicRef.current = topic;
    setSelectedHotspotTopic(topic);
    const cachedDetail = hotspotDetailsByTopicRef.current[topic];
    if (cachedDetail) {
      setHotspotDetail(cachedDetail);
      setHotspotDetailError('');
      setLoadingHotspotDetail(false);
    } else {
      setHotspotDetail((currentDetail) => (currentDetail?.topic === topic ? currentDetail : null));
    }
  }, []);

  const toggleHotspotsExpanded = useCallback(() => {
    setHotspotsExpanded((expanded) => {
      const nextExpanded = !expanded;
      if (!nextExpanded) {
        selectedHotspotTopicRef.current = null;
        setSelectedHotspotTopic(null);
        setHotspotDetail(null);
        setHotspotDetailError('');
      }
      return nextExpanded;
    });
  }, []);

  const handleAnalyzeHotspotStock = useCallback((stock: AlphaSiftHotspotDetail['stocks'][number]) => {
    const stockCode = String(stock.code || '').trim();
    if (!stockCode) {
      return;
    }
    const stockName = String(stock.name || stockCode).trim();
    navigate('/', {
      state: {
        stockCode,
        stockName,
        autoAnalyze: true,
        selectionSource: 'alphasift_hotspot',
      },
    });
  }, [navigate]);

  useEffect(() => {
    selectedHotspotTopicRef.current = selectedHotspotTopic;
  }, [selectedHotspotTopic]);

  useEffect(() => {
    if (!selectedHotspotTopic) {
      return;
    }
    void loadHotspotDetail(selectedHotspotTopic);
  }, [loadHotspotDetail, selectedHotspotTopic]);

  // 生效档位记录与恢复任务过期释放：恢复中的旧任务（如重启前 external
  // 任务在 compat 会话 404 过期）不得永久把表单钉在注定失败的档位。
  const effectiveEngineRef = useRef<ScreeningEngine | null>(null);
  const restoredHoldReleasedRef = useRef(false);

  // status 应用（mount 与 handleEnable 共用同一份）：enabled/available、
  // 生效引擎与来源、内置块一次落账。``respectRestoredTask`` 由挂载期
  // status 捕获显式传入（按不可变的 restoredTask 初值判定）：恢复中任务
  // 保持任务自身引擎，不被状态默认覆盖，且对 GET task 先于 GET status
  // 返回的顺序同样成立；handleEnable 用默认对齐服务端生效引擎。恢复
  // 保留已释放（任务先 404 过期）时按生效档位对齐并 pin 内置策略。
  const applyStatus = useCallback(
    (status: AlphaSiftStatus, options: { respectRestoredTask?: boolean } = {}) => {
      setEnabled(status.enabled);
      setAvailable(status.available);
      setBuiltinStatus(status.builtin || null);
      setEngineSource(String(status.engineSource || ''));
      const effectiveEngine: ScreeningEngine =
        status.engine === 'builtin' ? 'builtin' : 'external';
      effectiveEngineRef.current = effectiveEngine;
      if (options.respectRestoredTask && !restoredHoldReleasedRef.current) {
        return;
      }
      setScreeningEngine(effectiveEngine);
      if (options.respectRestoredTask && effectiveEngine === 'builtin') {
        setStrategy(BUILTIN_STRATEGY.id);
      }
    },
    [],
  );

  useEffect(() => {
    // 挂载初值捕获（restoredTask 是 useState 初值，引用不可变）：无论
    // GET task 与 GET status 哪个先返回，恢复任务的引擎与目录归属不变。
    const restoredTaskId = restoredTask?.taskId ?? null;
    const restoredEngine = restoredTask?.engine;
    let active = true;
    alphasiftApi
      .getStatus()
      .then((status) => {
        if (!active) {
          return;
        }
        applyStatus(status, { respectRestoredTask: restoredTaskId !== null });
        // 内置可用（显式开关或兼容回退）同样加载已披露的策略/热点目录：
        // builtin-only 显式 flag 部署不因外部适配层缺失而空转。恢复中
        // 任务按任务自身引擎请求目录（GET task 先到且已过期释放时按生效
        // 档位），而非配置默认引擎目录。
        if ((status.enabled && status.available) || status.builtin?.enabled) {
          const mountedEngine = restoredTaskId
            ? restoredHoldReleasedRef.current
              ? effectiveEngineRef.current || 'external'
              : restoredEngine || 'external'
            : status.engine === 'builtin'
              ? 'builtin'
              : 'external';
          void loadStrategies(mountedEngine);
          void loadHotspots(false);
        }
      })
      .catch(() => {
        if (active) {
          setEnabled(false);
          setAvailable(false);
        }
      });
    return () => {
      active = false;
    };
  }, [applyStatus, loadHotspots, loadStrategies, restoredTask]);

  // 恢复任务过期（404 无结果）时释放引擎保留：表单回落到生效档位与
  // 正确目录（404 先到时由挂载 status 处理对齐）。真实完成的旧任务
  // 身份不受影响——只有过期恢复任务触发释放。
  const releaseRestoredTaskHold = useCallback(() => {
    if (!restoredTask?.taskId || restoredHoldReleasedRef.current) {
      return;
    }
    restoredHoldReleasedRef.current = true;
    const effectiveEngine = effectiveEngineRef.current;
    if (!effectiveEngine) {
      return;
    }
    setScreeningEngine(effectiveEngine);
    if (effectiveEngine === 'builtin') {
      setStrategy(BUILTIN_STRATEGY.id);
    }
    void loadStrategies(effectiveEngine);
  }, [loadStrategies, restoredTask?.taskId]);

  useEffect(() => {
    if (!activeTaskId) {
      return undefined;
    }

    const pollingTaskId = activeTaskId;
    let active = true;
    let timer: ReturnType<typeof window.setTimeout> | undefined;

    function finishTask() {
      clearPersistedScreenTask();
      setActiveTaskId(null);
      setLoading(false);
    }

    function applyTaskStatus(task: AlphaSiftScreenTaskStatus) {
      const nextProgress = Number(task.progress ?? 0);
      setTaskProgress(Number.isFinite(nextProgress) ? nextProgress : 0);
      setTaskMessage(task.message || '');

      if (task.status === 'completed') {
        if (task.result) {
          applyScreenResult(task.result);
          setError('');
        } else {
          setError('选股任务已完成，但服务端未返回候选结果。');
          setCandidates([]);
          setScreenMeta(null);
        }
        finishTask();
        return;
      }

      if (task.status === 'failed') {
        setCandidates([]);
        setScreenMeta(null);
        setExpandedCode(null);
        setError(formatScreenTaskFailure(task.error || task.message));
        finishTask();
        return;
      }

      if (isRunningScreenTask(task.status)) {
        setLoading(true);
        timer = window.setTimeout(pollTask, SCREEN_TASK_POLL_INTERVAL_MS);
        return;
      }

      setError(`选股任务返回未知状态：${task.status || 'unknown'}`);
      finishTask();
    }

    async function pollTask() {
      try {
        const task = await alphasiftApi.getScreenTask(pollingTaskId);
        if (!active) {
          return;
        }
        applyTaskStatus(task);
      } catch (err) {
        if (!active) {
          return;
        }
        const parsedError = getParsedApiError(err);
        setError(formatParsedApiError(parsedError) || '暂时无法获取选股任务状态，稍后将自动重试。');
        if (isUnrecoverableScreenTaskError(parsedError)) {
          setCandidates([]);
          setScreenMeta(null);
          // 仅过期的是挂载期恢复的旧任务时释放引擎保留；本次会话新提交
          // 的任务 404 不改变档位。
          if (pollingTaskId === restoredTask?.taskId) {
            releaseRestoredTaskHold();
          }
          finishTask();
          return;
        }
        setLoading(true);
        timer = window.setTimeout(pollTask, SCREEN_TASK_POLL_INTERVAL_MS);
      }
    }

    void pollTask();

    return () => {
      active = false;
      if (timer) {
        window.clearTimeout(timer);
      }
    };
  }, [activeTaskId, applyScreenResult, releaseRestoredTaskHold, restoredTask?.taskId]);

  const handleEnable = async () => {
    setEnabling(true);
    setError('');
    try {
      // 与挂载共用同一 status 应用；直接复用 enable() 取得的同一份
      // status（不重复 GET）：生效引擎、来源与内置块一次落账，避免启用
      // 后仍按挂载前的默认引擎提交（compat 下 external 424）。
      const status = await alphasiftApi.enable();
      applyStatus(status);
      if ((status.enabled && status.available) || status.builtin?.enabled) {
        await loadStrategies(status.engine === 'builtin' ? 'builtin' : 'external');
        void loadHotspots(false);
      }
    } catch (err) {
      try {
        const status = await alphasiftApi.getStatus();
        setEnabled(status.enabled);
        setAvailable(status.available);
        setBuiltinStatus(status.builtin || null);
        setEngineSource(String(status.engineSource || ''));
      } catch {
        setEnabled(false);
        setAvailable(false);
      }
      setError(err instanceof Error ? err.message : '开启 AlphaSift 失败');
    } finally {
      setEnabling(false);
    }
  };

  const handleStrategyChange = (nextStrategy: string) => {
    if (nextStrategy !== strategy) {
      clearScreeningResults();
    }
    setStrategy(nextStrategy);
  };

  const handleMarketChange = (nextMarket: string) => {
    if (nextMarket !== market) {
      clearScreeningResults();
    }
    setMarket(nextMarket);
  };

  const handleMaxResultsChange = (nextMaxResults: number) => {
    if (nextMaxResults !== maxResults) {
      clearScreeningResults();
    }
    setMaxResults(nextMaxResults);
  };

  const handleSubmit = async () => {
    setLoading(true);
    setError('');
    setScreenMeta(null);
    setTaskProgress(0);
    setTaskMessage('正在提交选股任务...');
    try {
      const task = await alphasiftApi.startScreen({
        market,
        strategy,
        maxResults,
        engine: screeningEngine,
        // #187 true-only opt-in：默认请求形状不变，仅显式勾选时携带。
        ...(screeningEngine === 'builtin' && enableModelRerank ? { enableModelRerank: true } : {}),
      });
      persistScreenTask({
        taskId: task.taskId,
        market,
        strategy,
        maxResults,
        engine: screeningEngine,
      });
      setActiveTaskId(task.taskId);
      setTaskProgress(0);
      setTaskMessage(
        task.message || (screeningEngine === 'builtin' ? '内置选股任务已提交' : 'AlphaSift 选股任务已提交'),
      );
    } catch (err) {
      setCandidates([]);
      setLoading(false);
      setError(toApiErrorMessage(err, '选股任务提交失败，请稍后重试。'));
    }
  };

  const handleEngineChange = (nextEngine: ScreeningEngine) => {
    if (nextEngine !== screeningEngine) {
      clearScreeningResults();
      setScreeningEngine(nextEngine);
      // 模型重排是内置引擎专属 opt-in：切引擎时回到默认关。
      setEnableModelRerank(false);
      if (nextEngine === 'builtin') {
        setStrategy(BUILTIN_STRATEGY.id);
      }
      // 引擎切换加载所选目录（省略参数的生效默认只对应挂载初态）。
      void loadStrategies(nextEngine);
    }
  };

  return (
    <AppPage className="max-w-6xl space-y-6 pb-12 pt-6">
      <div className="flex flex-col gap-4 sm:flex-row sm:items-start sm:justify-between">
        <div className="flex items-center gap-3">
          <span className="grid h-7 w-7 place-items-center rounded-full border-2 border-cyan text-cyan shadow-[0_0_24px_hsl(var(--primary)/0.18)]">
            <PlusCircle className="h-4 w-4" />
          </span>
          <div>
            <h1 className="text-2xl font-bold tracking-normal text-foreground">AlphaSift 选股</h1>
            <p className="mt-1 text-sm text-secondary-text">开启后通过内置 AlphaSift 适配层生成候选股票，并补充 DSA 数据与新闻</p>
          </div>
        </div>

        <div className="inline-flex w-fit items-center gap-2 rounded-2xl border border-border/70 bg-card/80 px-4 py-2 text-sm shadow-soft-card">
          <span className={`h-2.5 w-2.5 rounded-full ${screeningAvailable ? 'bg-success' : 'bg-warning'}`} />
          <span className="font-medium text-secondary-text">{statusText}</span>
        </div>
      </div>

      {!enabled && !builtinEnabled ? (
        <InlineAlert
          variant="info"
          title="AlphaSift 未开启"
          message="点击后写入 ALPHASIFT_ENABLED=true；AlphaSift 已随后端依赖安装，若适配层缺失请先更新依赖或重建后端。"
          action={
            <Button size="sm" isLoading={enabling} loadingText="开启中..." onClick={() => void handleEnable()}>
              开启 AlphaSift
            </Button>
          }
        />
      ) : null}

      {enabled && !available && !builtinEnabled ? (
        <InlineAlert
          variant="warning"
          title="AlphaSift 适配层不可用"
          message="适配层当前不可用，请先确认后端已安装依赖并重启服务，必要时执行 pip install -r requirements.txt 或使用设置页/服务端 /install 接口进行修复安装。"
        />
      ) : null}

      <InlineAlert
        variant="warning"
        title="实验功能与风险提示"
        message="AlphaSift 选股仍处于实验性质，结果仅用于研究和辅助判断，不构成投资建议；市场有风险，交易决策和损益由使用者自行承担。"
      />

      {loading ? (
        <InlineAlert
          variant="info"
          title="选股任务运行中"
          message={`${taskMessage || '正在执行 AlphaSift 选股'}。任务 ID：${activeTaskId ? activeTaskId.slice(0, 12) : '-'}`}
        />
      ) : null}

      {error ? <InlineAlert variant="danger" title="调用失败" message={error} /> : null}

      <section className="rounded-2xl border border-border/80 bg-card/95 p-4 shadow-soft-card">
        <div className="mb-4 flex flex-col gap-3 lg:flex-row lg:items-start lg:justify-between">
          <div className="flex items-start gap-3">
            <span className="grid h-10 w-10 shrink-0 place-items-center rounded-full bg-orange-500/10 text-orange-500 shadow-[0_10px_30px_rgba(249,115,22,0.16)]">
              <Flame className="h-5 w-5" />
            </span>
            <div>
              <h2 className="text-lg font-bold tracking-normal text-foreground">热点题材</h2>
              <p className="mt-1 text-xs leading-5 text-secondary-text">
                来自 AlphaSift 最新 hotspot 能力；capital_heat、balanced_alpha 等策略会把 theme_heat 纳入评分。
              </p>
            </div>
          </div>
          <div className="flex flex-col items-start gap-2 lg:items-end">
            <div className="flex flex-wrap items-center gap-2">
              <Button
                size="sm"
                variant="secondary"
                disabled={!screeningAvailable}
                onClick={toggleHotspotsExpanded}
              >
                <Bookmark className="h-4 w-4" />
                {hotspotsExpanded ? '收起热点题材' : `展开热点题材${hotspots.length ? `（${hotspots.length}）` : ''}`}
                <ChevronDown className={`h-4 w-4 transition-transform ${hotspotsExpanded ? 'rotate-180' : ''}`} />
              </Button>
              {hotspotsExpanded ? (
              <Button
                size="sm"
                variant="secondary"
                isLoading={loadingHotspots}
                loadingText="刷新中..."
                disabled={!screeningAvailable || loadingHotspots}
                onClick={() => void loadHotspots(true)}
              >
                <RefreshCw className="h-4 w-4" />
                刷新热点题材
              </Button>
              ) : null}
            </div>
            <p className="text-xs text-secondary-text">更新时间：{formatHotspotUpdatedAt(hotspotsUpdatedAt)}</p>
          </div>
        </div>

        {hotspotError ? (
          <p className="mb-3 rounded-xl border border-warning/30 bg-warning/10 px-3 py-2 text-xs text-warning">
            {hotspotError}
          </p>
        ) : null}

        {!hotspotsExpanded ? (
          <div className="flex flex-col gap-2 rounded-xl border border-border/70 bg-surface/70 px-4 py-3 text-sm text-secondary-text sm:flex-row sm:items-center sm:justify-between">
            <span>
              {hotspots.length > 0
                ? `已缓存 ${hotspots.length} 个热点题材，展开后可查看热度、阶段和发酵路线。`
                : '热点题材默认折叠；展开后可读取缓存，点击刷新才拉取实时数据。'}
            </span>
            <span className="text-xs">实时详情会在选择具体题材后加载</span>
          </div>
        ) : hotspots.length === 0 ? (
          <div className="rounded-xl border border-dashed border-border bg-surface/70 px-4 py-6 text-sm text-secondary-text">
            点击刷新后会拉取热点概念/行业排行、热度分、生命周期阶段和活跃龙头。
          </div>
        ) : (
          <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3 2xl:grid-cols-4">
            {hotspots.map((item, index) => {
              const selected = selectedHotspotTopic === item.topic;
              const strength = getHotspotStrength(item, index);
              const iconMeta = getHotspotIcon(item.name || item.topic);
              const Icon = iconMeta.icon;
              return (
              <button
                key={`${item.topic}-${item.rank ?? ''}`}
                className={`group relative min-h-[116px] overflow-hidden rounded-xl border px-3 py-3 text-left transition-all ${
                  selected
                    ? 'border-orange-400 bg-gradient-to-br from-orange-500/10 via-card to-card shadow-[0_0_0_1px_rgba(249,115,22,0.16),0_18px_44px_rgba(249,115,22,0.14)]'
                    : 'border-border/80 bg-card hover:-translate-y-0.5 hover:border-orange-300/70 hover:shadow-soft-card'
                }`}
                type="button"
                onClick={() => handleHotspotSelect(item.topic)}
              >
                <div className="flex items-start justify-between gap-3">
                  <div className="flex min-w-0 items-start gap-3">
                    <span
                      className={`grid h-6 w-6 shrink-0 place-items-center rounded-full text-xs font-bold ${
                        index < 3 ? 'bg-orange-500 text-white shadow-[0_8px_24px_rgba(249,115,22,0.24)]' : 'bg-surface text-secondary-text'
                      }`}
                    >
                      {index + 1}
                    </span>
                    <span className={`grid h-9 w-9 shrink-0 place-items-center rounded-full ${iconMeta.className}`}>
                      <Icon className="h-5 w-5" />
                    </span>
                    <div className="min-w-0">
                      <p className="truncate text-sm font-bold text-foreground">{item.name || item.topic}</p>
                      <span className={`mt-1 inline-flex rounded-md px-1.5 py-0.5 text-[11px] font-semibold ${strength.className}`}>
                        {strength.label}
                      </span>
                    </div>
                  </div>
                  <span className="shrink-0 text-2xl font-black leading-none text-orange-500">
                    {formatNumber(item.heatScore, 0)}
                  </span>
                </div>
                <div className="mt-4 grid max-w-[72%] gap-1 text-[11px] text-secondary-text">
                  <span>涨跌幅 <strong className="font-semibold text-foreground">{formatHotspotMetric(item.changePct)}%</strong></span>
                  <span>趋势 <strong className="font-semibold text-foreground">{formatHotspotMetric(item.trendScore)}</strong> · 持续 <strong className="font-semibold text-foreground">{formatHotspotMetric(item.persistenceScore)}</strong></span>
                  <span>{getHotspotSampleText(item)} · 龙头 {getHotspotLeadersText(item)}</span>
                </div>
                <div className="absolute bottom-3 right-3 opacity-95 transition-transform group-hover:scale-105">
                  <MiniSparkline score={item.heatScore} selected={selected} />
                </div>
              </button>
              );
            })}
          </div>
        )}

        {hotspotsExpanded && selectedHotspotTopic ? (
          <div className="mt-4 rounded-xl border border-border/80 bg-surface/80 p-4">
            <div className="mb-3 flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
              <div>
                <h3 className="text-sm font-semibold text-foreground">
                  {hotspotDetail?.name || selectedHotspotTopic}
                </h3>
                <p className="mt-1 text-xs leading-5 text-secondary-text">
                  {loadingHotspotDetail ? '正在读取发酵路线与概念股...' : hotspotDetail?.summary || '点击题材查看发酵路线与概念股。'}
                </p>
                {hotspotDetail?.canonicalTopic && hotspotDetail.canonicalTopic !== selectedHotspotTopic ? (
                  <p className="mt-1 text-[11px] text-secondary-text">标准题材：{hotspotDetail.canonicalTopic}</p>
                ) : null}
              </div>
              <div className="flex flex-wrap items-center gap-2">
                {hotspotDetail?.qualityStatus ? (
                  <span className="w-fit rounded-full bg-warning/10 px-3 py-1 text-xs font-semibold text-warning">
                    质量 {hotspotDetail.qualityStatus}
                  </span>
                ) : null}
                {hotspotDetail?.fallbackUsed || hotspotDetail?.stale ? (
                  <span className="w-fit rounded-full bg-warning/10 px-3 py-1 text-xs font-semibold text-warning">
                    {hotspotDetail.staleAgeHours != null ? `缓存回退 ${formatNumber(hotspotDetail.staleAgeHours, 1)}h` : '缓存回退'}
                  </span>
                ) : null}
                {hotspotDetail?.stockCount != null ? (
                  <span className="w-fit rounded-full bg-orange-500/10 px-3 py-1 text-xs font-semibold text-orange-500">
                    概念股 {hotspotDetail.stockCount}
                  </span>
                ) : null}
              </div>
            </div>

            {hotspotDetailError ? (
              <p className="mb-3 rounded-xl border border-warning/30 bg-warning/10 px-3 py-2 text-xs text-warning">
                {hotspotDetailError}
              </p>
            ) : null}

            {hotspotDetail && ((hotspotDetail.missingFields || []).length > 0 || (hotspotDetail.sourceErrors || []).length > 0) ? (
              <details className="mb-3 rounded-xl border border-warning/30 bg-warning/10 px-3 py-2 text-xs text-warning">
                <summary className="cursor-pointer font-semibold">详情数据已降级，展开查看原因</summary>
                <div className="mt-2 space-y-1 leading-5">
                  {(hotspotDetail.missingFields || []).length > 0 ? (
                    <p>缺失字段：{(hotspotDetail.missingFields || []).join('、')}</p>
                  ) : null}
                  {(hotspotDetail.sourceErrors || []).slice(0, 4).map((message, index) => (
                    <p key={`${message}-${index}`}>{message}</p>
                  ))}
                </div>
              </details>
            ) : null}

            {hotspotDetail ? (
              <div className="grid gap-4 lg:grid-cols-[1fr_1.3fr]">
                <div>
                  <p className="mb-3 flex items-center gap-1.5 text-xs font-semibold text-secondary-text">
                    <Clock3 className="h-3.5 w-3.5 text-orange-500" />
                    发酵时间线
                  </p>
                  <div className="relative space-y-0 pl-4 before:absolute before:bottom-3 before:left-[5px] before:top-2 before:w-px before:bg-border">
                    {getHotspotRouteItems(hotspotDetail).map((item, index) => (
                      <div key={`${item.title}-${index}`} className="relative pb-4 last:pb-0">
                        <span className="absolute -left-4 top-1 h-2.5 w-2.5 rounded-full border border-orange-400 bg-card" />
                        <div className="rounded-lg border border-border/70 bg-card/80 p-3">
                          <p className="text-[11px] font-semibold text-orange-500">{getRouteTimeLabel(item)}</p>
                          <p className="mt-1 text-xs font-semibold text-foreground">{item.title}</p>
                          <p className="mt-1 text-xs leading-5 text-secondary-text">{item.description}</p>
                          {item.source ? <p className="mt-2 text-[11px] text-secondary-text">来源 {item.source}</p> : null}
                        </div>
                      </div>
                    ))}
                  </div>
                </div>
                <div>
                  <p className="mb-2 text-xs font-semibold text-secondary-text">概念股</p>
                  <div className="grid gap-2 sm:grid-cols-2">
                    {(hotspotDetail.stocks || []).slice(0, 10).map((stock) => (
                      <div key={`${stock.code || stock.name}`} className="rounded-lg border border-border/70 bg-card/80 p-3">
                        <div className="flex items-start justify-between gap-2">
                          <div className="min-w-0">
                            <p className="truncate text-xs font-semibold text-foreground">{stock.name || stock.code || '-'}</p>
                            <p className="mt-1 text-[11px] text-secondary-text">{stock.code || '-'}</p>
                          </div>
                          <div className="flex shrink-0 items-center gap-1">
                            <span className="rounded-full bg-cyan/10 px-2 py-1 text-[11px] font-semibold text-cyan">
                              {stock.role || '概念股'}
                            </span>
                            {stock.code ? (
                              <button
                                type="button"
                                aria-label={`分析 ${stock.name || stock.code}`}
                                className="inline-flex h-7 items-center gap-1 rounded-full border border-cyan/30 bg-cyan/10 px-2 text-[11px] font-semibold text-cyan transition-colors hover:border-cyan hover:bg-cyan/15 hover:text-foreground"
                                onClick={() => handleAnalyzeHotspotStock(stock)}
                              >
                                <Play className="h-3 w-3" />
                                分析
                              </button>
                            ) : null}
                          </div>
                        </div>
                        <p className="mt-2 text-[11px] text-secondary-text">
                          涨跌幅 {formatStockChangeText(stock.changePct)} · 热度 {formatNumber(stock.hotStockScore, 0)}
                        </p>
                        {stock.source || stock.sourceConfidence != null || stock.fallbackUsed ? (
                          <p className="mt-1 text-[11px] text-secondary-text">
                            来源 {stock.source || '-'}
                            {stock.sourceConfidence != null ? ` · 置信 ${formatPercent(stock.sourceConfidence)}` : ''}
                            {stock.fallbackUsed ? ' · 回退' : ''}
                          </p>
                        ) : null}
                      </div>
                    ))}
                  </div>
                </div>
              </div>
            ) : null}
          </div>
        ) : null}
      </section>

      <section className="rounded-2xl border border-cyan/35 bg-card/95 p-4 shadow-soft-card">
        <div className="mb-4 flex items-center justify-between gap-3">
          <div>
            <h2 className="text-sm font-semibold text-foreground">选择策略</h2>
            <p className="mt-1 text-xs text-secondary-text">
              {isBuiltinRun
                ? `内置规则引擎：确定性评分、零模型调用；当前策略 ${selectedStrategyTitle}。`
                : '策略来自 AlphaSift；DSA 会对候选补充行情、基本面和新闻上下文。'}
            </p>
          </div>
          <span className="rounded-full border border-cyan/30 bg-cyan/10 px-3 py-1 text-xs font-semibold text-cyan">
            {selectedStrategyTag}
          </span>
        </div>

        <div className="mb-4 inline-flex rounded-xl border border-border bg-surface/80 p-1 text-xs font-medium">
          <button
            type="button"
            disabled={loading || externalUnavailableForSelection}
            onClick={() => handleEngineChange('external')}
            title={
              externalUnavailableForSelection
                ? builtinEnabled
                  ? '外部 AlphaSift 未开启或适配层不可用：内置引擎已承接'
                  : '开启 AlphaSift 且适配层可用后可切换外部引擎'
                : undefined
            }
            className={`rounded-lg px-3 py-1.5 transition-colors disabled:cursor-not-allowed disabled:opacity-50 ${
              !isBuiltinRun ? 'bg-cyan/15 text-cyan' : 'text-secondary-text hover:text-foreground'
            }`}
          >
            AlphaSift 引擎
          </button>
          <button
            type="button"
            disabled={loading || !builtinEnabled}
            onClick={() => handleEngineChange('builtin')}
            className={`rounded-lg px-3 py-1.5 transition-colors disabled:cursor-not-allowed disabled:opacity-50 ${
              isBuiltinRun ? 'bg-cyan/15 text-cyan' : 'text-secondary-text hover:text-foreground'
            }`}
          >
            内置引擎{builtinStatus?.strategyVersion ? ` v${builtinStatus.strategyVersion}` : ''}
          </button>
        </div>
        {!builtinEnabled ? (
          <p className="mb-4 text-xs text-secondary-text">
            内置选股未启用（SCREENING_BUILTIN_ENABLED=false）：可在设置页开启后使用确定性双低规则引擎。
          </p>
        ) : null}

        <div className="grid gap-2 md:grid-cols-2 xl:grid-cols-4">
          {strategies.length > 0 ? (
            strategies.map((item) => {
              const selected = item.id === strategy;
              return (
                <button
                  key={item.id}
                  className={`min-h-28 rounded-xl border p-4 text-left transition-all ${
                    selected
                      ? 'border-cyan bg-cyan/10 shadow-[0_0_0_1px_hsl(var(--primary)/0.15),0_16px_36px_hsl(var(--primary)/0.12)]'
                      : 'border-border/80 bg-surface/70 hover:border-cyan/45 hover:bg-hover/70'
                  }`}
                  type="button"
                  disabled={loading || loadingStrategies}
                  onClick={() => handleStrategyChange(item.id)}
                >
                  <span className="text-base font-semibold text-foreground">{item.name || item.title || item.id}</span>
                  <span className="mt-2 block text-sm leading-6 text-secondary-text">{item.description || item.id}</span>
                  <span className="mt-3 inline-flex text-xs font-semibold text-cyan">
                    {item.category || item.tag || item.tags?.[0] || item.id}
                  </span>
                </button>
              );
            })
          ) : isBuiltinRun ? (
            // 服务端策略列表未载入（如仅显式开关、未启用 AlphaSift）时的
            // 固定双低卡兜底；兼容路径下列表来自 /strategies 的 pinned 清单。
            <button
              key={BUILTIN_STRATEGY.id}
              className="min-h-28 rounded-xl border border-cyan bg-cyan/10 p-4 text-left shadow-[0_0_0_1px_hsl(var(--primary)/0.15),0_16px_36px_hsl(var(--primary)/0.12)]"
              type="button"
              disabled
            >
              <span className="text-base font-semibold text-foreground">{BUILTIN_STRATEGY.name}</span>
              <span className="mt-2 block text-sm leading-6 text-secondary-text">{BUILTIN_STRATEGY.description}</span>
              <span className="mt-3 inline-flex text-xs font-semibold text-cyan">双低 · 零生成调用</span>
            </button>
          ) : loadingStrategies ? (
            <div className="rounded-xl border border-dashed border-border bg-surface/70 p-4 text-sm text-secondary-text">
              正在读取可用策略...
            </div>
          ) : (
            <div className="rounded-xl border border-dashed border-border bg-surface/70 p-4 text-sm text-secondary-text">
              {strategyLoadError || 'AlphaSift 策略列表暂未载入，可在下方手动输入策略参数。'}
            </div>
          )}
        </div>
      </section>

      <section className="rounded-2xl border border-border bg-card/95 p-4 shadow-soft-card">
        <div className="mb-4 flex items-center gap-2 text-sm font-semibold text-foreground">
          <SlidersHorizontal className="h-4 w-4 text-cyan" />
          参数设置
        </div>

        <div className="grid gap-4 lg:grid-cols-[1fr_1.2fr_180px_auto] lg:items-end">
          <label className="space-y-2 text-xs font-medium text-secondary-text">
            市场
            <select
              className="h-11 w-full rounded-xl border border-border bg-surface px-3 text-sm text-foreground outline-none transition-colors focus:border-cyan"
              value={market}
              disabled={loading}
              onChange={(event) => handleMarketChange(event.target.value)}
            >
              {MARKETS.map((item) => (
                <option key={item.id} value={item.id}>
                  {item.label}
                </option>
              ))}
            </select>
          </label>

          <label className="space-y-2 text-xs font-medium text-secondary-text">
            策略参数
            <input
              className="h-11 w-full rounded-xl border border-border bg-surface px-3 text-sm text-foreground outline-none transition-colors focus:border-cyan"
              value={strategy}
              disabled={loading || isBuiltinRun}
              onChange={(event) => handleStrategyChange(event.target.value)}
            />
          </label>

          <label className="space-y-2 text-xs font-medium text-secondary-text">
            返回数量
            <input
              className="h-11 w-full rounded-xl border border-border bg-surface px-3 text-sm text-foreground outline-none transition-colors focus:border-cyan"
              type="number"
              min={1}
              max={100}
              value={maxResults}
              disabled={loading}
              onChange={(event) => handleMaxResultsChange(Number(event.target.value))}
            />
          </label>

          {isBuiltinRun ? (
            <label className="flex items-start gap-2 self-end pb-2 text-xs font-medium text-secondary-text">
              <input
                className="mt-0.5 h-4 w-4 accent-[hsl(var(--primary))]"
                type="checkbox"
                checked={enableModelRerank}
                disabled={loading}
                onChange={(event) => setEnableModelRerank(event.target.checked)}
              />
              <span>
                模型重排
                <span className="mt-0.5 block font-normal leading-4 text-secondary-text/80">
                  经统一原生模型入口对合格候选重排；失败自动保留规则排序
                </span>
              </span>
            </label>
          ) : null}

          <Button
            className="h-11 min-w-40"
            isLoading={loading}
            loadingText="筛选中..."
            // external 目录切换的加载窗口内禁止提交：避免用旧引擎目录的
            // 过期策略 ID 以新引擎落单（服务端将 422/424）。builtin 切换
            // 已显式 pin dual_low，不依赖目录加载完成。
            disabled={!canRunScreening || loading || (loadingStrategies && !isBuiltinRun)}
            onClick={() => void handleSubmit()}
          >
            <Play className="h-4 w-4" />
            运行选股
          </Button>
        </div>
      </section>

      <section className="rounded-2xl border border-border bg-card/95 p-4 shadow-soft-card">
        <div className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
          <div className="flex items-center gap-3">
            <span
              className={`grid h-7 w-7 place-items-center rounded-full ${
                candidates.length > 0 ? 'text-success' : canRunScreening ? 'text-cyan' : 'text-warning'
              }`}
            >
              {candidates.length > 0 ? <CheckCircle2 className="h-5 w-5" /> : <CircleAlert className="h-5 w-5" />}
            </span>
            <div>
              <h2 className="text-sm font-semibold text-foreground">
                {loading ? '选股运行中' : candidates.length > 0 ? '选股完成' : canRunScreening ? '等待运行' : '等待开启'}
              </h2>
              <p className="mt-1 text-xs text-secondary-text">
                {loading
                  ? `${taskMessage || '正在执行 AlphaSift 选股'} · ${taskProgress}%`
                  : `当前策略：${resultStrategy} · ${MARKETS.find((item) => item.id === market)?.label}`}
              </p>
            </div>
          </div>
          <div className="grid gap-1 text-xs text-secondary-text sm:text-right">
            <span>任务：{activeTaskId ? activeTaskId.slice(0, 12) : '-'}</span>
            <span>Run ID：{screenMeta?.runId || '-'}</span>
            {isBuiltinRun && screenMeta ? (
              <>
                <span>
                  引擎：内置规则 v{screenMeta.strategyVersion || '-'} ·{' '}
                  {screenMeta.llmRanked
                    ? '模型重排（已采用）'
                    : screenMeta?.rerank
                      ? '规则排序＋未采纳'
                      : '规则排序（零生成调用）'}
                </span>
                <span>
                  准入 {screenMeta.eligibleCount ?? '-'} · 过滤后 {screenMeta.afterFilterCount ?? '-'} · 候选 {screenMeta.candidateCount ?? candidates.length}
                </span>
                <span>
                  快照：{screenMeta.snapshotSource || '-'} · 供应商观测 {screenMeta.snapshotObservedAt || '-'}（{screenMeta.snapshotPhase || '-'} 会话 · 交易日 {screenMeta.sessionDate || '-'}）· 抓取 {screenMeta.snapshotFetchedAt || '-'}
                </span>
              </>
            ) : (
              <>
                <span>
                  快照 {screenMeta?.snapshotCount ?? '-'} · 过滤后 {screenMeta?.afterFilterCount ?? '-'} · 候选 {screenMeta?.candidateCount ?? candidates.length}
                </span>
                <span>
                  LLM：{screenMeta?.llmRanked ? '已重排' : screenMeta ? '未重排' : '-'}
                  {screenMeta?.llmCoverage != null ? ` · 覆盖 ${formatPercent(screenMeta.llmCoverage)}` : ''}
                </span>
                <span>
                  DSA增强：{screenMeta?.dsaEnrichment?.enrichedCount ?? '-'} / {screenMeta?.dsaEnrichment?.requestedCount ?? '-'}
                </span>
              </>
            )}
          </div>
        </div>

        {isBuiltinRun && screenMeta && screenMeta.persisted === false ? (
          <p className="mt-3 rounded-xl border border-destructive/40 bg-destructive/10 px-3 py-2 text-xs leading-5 text-destructive">
            存储失败：本次结果未能落库，不可回读、不可晋升；失败原因见降级披露。
          </p>
        ) : null}
        {isBuiltinRun && screenMeta?.rerank ? (
          <p
            className={`mt-3 rounded-xl border px-3 py-2 text-xs leading-5 ${
              screenMeta.rerank.status === 'applied'
                ? 'border-cyan/40 bg-cyan/10 text-foreground'
                : 'border-border/70 bg-surface/70 text-secondary-text'
            }`}
          >
            {screenMeta.rerank.status === 'applied'
              ? `模型重排已采用（${screenMeta.rerank.model || '未知模型'}）：${screenMeta.rerank.summary || screenMeta.rerank.reason}`
              : // 面向用户只显示可读原因；机器状态码（fallback_* 等）留在数据契约。
                `模型重排未采用：${screenMeta.rerank.reason}`}
          </p>
        ) : null}
        {isBuiltinRun && screenMeta?.dataScope ? (
          <p className="mt-3 rounded-xl border border-border/70 bg-surface/70 px-3 py-2 text-xs leading-5 text-secondary-text">
            {screenMeta.dataScope}
          </p>
        ) : null}
        {isBuiltinRun && (screenMeta?.funnel?.length || 0) > 0 ? (
          <div className="mt-3 flex flex-wrap gap-2 text-xs">
            {(screenMeta?.funnel || []).map((step) => (
              <span
                key={step.stage}
                className="rounded-lg border border-border/70 bg-surface/70 px-2.5 py-1 text-secondary-text"
              >
                {step.stage}：{step.countIn} → {step.countOut}
              </span>
            ))}
          </div>
        ) : null}
      </section>

      {screenMeta && alertMessages.length > 0 ? (
        <InlineAlert
          variant={llmDegraded ? 'warning' : 'info'}
          title={llmDegraded ? 'LLM 已降级' : isBuiltinRun ? '内置引擎提示' : 'AlphaSift 提示'}
          message={<ScreenAlertMessage messages={alertMessages} />}
        />
      ) : null}

      <section className="rounded-2xl border border-border bg-card/95 p-4 shadow-soft-card">
        <div className="mb-5 flex flex-col gap-2 sm:flex-row sm:items-end sm:justify-between">
          <div>
            <h2 className="text-base font-semibold text-foreground">选股结果</h2>
            <p className="mt-2 max-w-3xl text-sm leading-6 text-secondary-text">
              {isBuiltinRun
                ? screenMeta?.llmRanked
                  ? '候选顺序为已采用的模型重排结果，评分与因子披露仍来自内置固定规则；候选不追加新闻或基本面增强，因子披露见展开详情。'
                  : '内置引擎按固定规则评分排序；候选不追加新闻或基本面增强，因子披露见展开详情。'
                : 'AlphaSift 返回候选后，DSA 会对前几名补充行情、基本面、新闻和辅助摘要。'}
            </p>
          </div>
          <div className="flex items-center gap-2 rounded-full border border-border bg-surface px-3 py-2 text-xs text-secondary-text">
            <Search className="h-4 w-4 text-cyan" />
            {candidates.length} 条候选
          </div>
        </div>

        {promotableRunId && candidates.length > 0 ? (
          <div className="mb-4 flex flex-col gap-3 rounded-xl border border-border bg-surface/70 px-4 py-3 sm:flex-row sm:items-center sm:justify-between">
            <div className="flex items-center gap-3 text-sm text-secondary-text">
              <label className="flex items-center gap-2 font-medium text-foreground">
                <input
                  type="checkbox"
                  className="h-4 w-4 accent-cyan"
                  checked={allSelectableSelected}
                  disabled={promotionBusy}
                  onChange={toggleAllCandidateSelection}
                  aria-label="全选候选"
                />
                全选
              </label>
              <span>
                已选 {selectedCandidateCodes.length} / {candidates.length} 条
                {selectionTruncated ? '（晋升单次最多 50 条，全选取前 50）' : ''}
              </span>
            </div>
            <div className="flex items-center gap-2">
              <button
                type="button"
                className="rounded-lg border border-border bg-surface px-4 py-2 text-sm font-semibold text-foreground transition-colors hover:bg-hover disabled:cursor-not-allowed disabled:opacity-50"
                disabled={promotionBusy || selectedCandidateCodes.length === 0}
                onClick={() => void handlePromote('watchlist')}
              >
                加入自选
              </button>
              <button
                type="button"
                className="rounded-lg bg-cyan px-4 py-2 text-sm font-semibold text-white transition-colors hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-50"
                disabled={promotionBusy || selectedCandidateCodes.length === 0}
                onClick={() => void handlePromote('analysis')}
              >
                提交分析
              </button>
            </div>
          </div>
        ) : null}

        {promotionError ? (
          <p className="mb-4 rounded-xl border border-warning/40 bg-warning/10 px-4 py-3 text-sm text-warning">
            {promotionError}
          </p>
        ) : null}

        {promotionNotice ? (
          <div className="mb-4 rounded-xl border border-border bg-surface/80 px-4 py-3 text-sm">
            <p className="font-semibold text-foreground">
              {promotionNotice.action === 'watchlist' ? '加入自选结果' : '提交分析结果'}
              ：
              {promotionNotice.action === 'watchlist'
                ? `新增 ${promotionNotice.addedCount} 条`
                : `新提交 ${promotionNotice.submittedCount} 个任务`}
              {promotionNotice.duplicateCount > 0 ? ` · 重复跳过 ${promotionNotice.duplicateCount}` : ''}
              {promotionNotice.alreadyPromotedCount > 0 ? ` · 已晋升 ${promotionNotice.alreadyPromotedCount}` : ''}
              {promotionNotice.rejectedCount > 0 ? ` · 拒绝 ${promotionNotice.rejectedCount}` : ''}
            </p>
            {promotionNotice.action === 'analysis' &&
            promotionNotice.items.some((item) => item.status === 'submitted') ? (
              <p className="mt-1 text-secondary-text">
                任务{' '}
                {promotionNotice.items
                  .filter((item) => item.status === 'submitted')
                  .map((item) => item.taskId)
                  .join('、')}{' '}
                已加入队列，
                <button
                  type="button"
                  className="font-semibold text-cyan hover:underline"
                  onClick={() => navigate('/')}
                >
                  到首页查看进度与报告
                </button>
                ；同一晋升操作重试不会创建第二份报告。
              </p>
            ) : null}
            {promotionNotice.items.some((item) => item.status === 'rejected') ? (
              <p className="mt-1 text-warning">
                未晋升：
                {promotionNotice.items
                  .filter((item) => item.status === 'rejected')
                  .map((item) => `${item.requestedCode}（${item.reason || 'rejected'}）`)
                  .join('，')}
              </p>
            ) : null}
          </div>
        ) : null}

        {candidates.length === 0 ? (
          <div className="rounded-xl border border-dashed border-border bg-surface/70 px-5 py-10 text-center">
            <p className="text-sm font-medium text-foreground">
              {screenMeta ? '本次运行无合格候选' : '暂无结果'}
            </p>
            <p className="mt-2 text-sm text-secondary-text">
              {screenMeta
                ? `硬过滤后 ${screenMeta.afterFilterCount ?? 0} 条候选；漏斗与降级披露见上方。`
                : isBuiltinRun
                  ? '内置引擎已就绪，点击“运行选股”生成候选列表。'
                  : '开启 AlphaSift 后点击“运行选股”生成候选列表。'}
            </p>
          </div>
        ) : (
          <div className="overflow-hidden rounded-xl border border-border">
            <table className="w-full min-w-[860px] border-collapse text-sm">
              <thead className="bg-surface text-left text-xs text-secondary-text">
                <tr>
                  {promotableRunId ? (
                    <th className="w-10 px-3 py-3" aria-label="选择列" />
                  ) : null}
                  <th className="w-14 px-4 py-3 font-semibold">#</th>
                  <th className="px-4 py-3 font-semibold">代码</th>
                  <th className="px-4 py-3 font-semibold">名称</th>
                  <th className="px-4 py-3 font-semibold">行业</th>
                  <th className="px-4 py-3 font-semibold">价格</th>
                  <th className="px-4 py-3 font-semibold">涨跌幅</th>
                  <th className="px-4 py-3 font-semibold">评分</th>
                  <th className="px-4 py-3 font-semibold">LLM</th>
                  <th className="px-4 py-3 font-semibold">风险</th>
                  <th className="px-4 py-3 font-semibold">详情</th>
                </tr>
              </thead>
              <tbody>
                {candidates.map((item) => {
                  const expanded = expandedCode === item.code;
                  const factors = getFactorEntries(item);
                  const missingFactors = (item.missingFactors || []).filter(Boolean);
                  const llmInsightAvailable = hasLlmInsight(item);
                  const llmFallbackText =
                    llmDegraded && !llmInsightAvailable
                      ? '本次 LLM 重排失败或未返回判断，当前展示的是本地因子评分结果。'
                      : '暂无 LLM 判断';
                  const dsaWarnings = item.dsaContext?.warnings || [];
                  const dsaNews = item.dsaNews || [];
                  return (
                    <Fragment key={`${item.rank}-${item.code}`}>
                      <tr className="border-t border-border align-top transition-colors hover:bg-hover/50">
                        {promotableRunId ? (
                          <td className="px-3 py-3">
                            <input
                              type="checkbox"
                              className="h-4 w-4 accent-cyan"
                              checked={selectedCandidateSet.has(item.code)}
                              disabled={
                                promotionBusy ||
                                // 单请求上限与后端准入一致：满员时未勾选行
                                // 禁用（取消勾选仍可用），避免必败 422。
                                (!selectedCandidateSet.has(item.code) &&
                                  selectedCandidateCodes.length >= PROMOTION_MAX_CODES)
                              }
                              onChange={() => toggleCandidateSelection(item.code)}
                              aria-label={`选择 ${item.code}`}
                            />
                          </td>
                        ) : null}
                        <td className="px-4 py-3 text-secondary-text">{item.rank}</td>
                        <td className="px-4 py-3 font-mono font-semibold text-foreground">{item.code}</td>
                        <td className="px-4 py-3 font-semibold text-foreground">{item.name || '-'}</td>
                        <td className="px-4 py-3 text-secondary-text">{item.industry || '-'}</td>
                        <td className="px-4 py-3 text-secondary-text">{formatNumber(item.price)}</td>
                        <td className="px-4 py-3 text-secondary-text">{formatNumber(item.changePct)}%</td>
                        <td className="px-4 py-3 font-bold text-cyan">{formatScore(item.score ?? item.finalScore ?? item.screenScore)}</td>
                        <td className="px-4 py-3 text-secondary-text">{isBuiltinRun ? '—' : llmDegraded ? '未重排' : formatScore(item.llmScore)}</td>
                        <td className="px-4 py-3">
                          <span className="rounded-lg bg-success/10 px-2.5 py-1 text-xs font-semibold text-success">
                            {item.riskLevel || 'unknown'}
                          </span>
                        </td>
                        <td className="px-4 py-3">
                          <button
                            className="text-sm font-semibold text-cyan transition-colors hover:text-foreground"
                            type="button"
                            onClick={() => setExpandedCode(expanded ? null : item.code)}
                          >
                            {expanded ? '收起' : '展开查看'}
                          </button>
                        </td>
                      </tr>
                      {expanded ? (
                        <tr className="border-t border-border bg-surface/45">
                          <td colSpan={promotableRunId ? 11 : 10} className="px-4 py-4">
                            <div className="grid gap-4 lg:grid-cols-[1.1fr_1fr]">
                              <div className="space-y-3">
                                <div>
                                  <p className="text-xs font-semibold text-secondary-text">摘要</p>
                                  <p className="mt-1 text-sm leading-6 text-foreground">{getCandidateReason(item)}</p>
                                  {missingFactors.length > 0 ? (
                                    <p className="mt-1 text-xs text-warning">
                                      软因子缺失（按策略降级取中性分）：{missingFactors.join('、')}
                                    </p>
                                  ) : null}
                                </div>
                                <div>
                                  <p className="text-xs font-semibold text-secondary-text">操作信号</p>
                                  <p className="mt-1 text-sm text-foreground">{getSignal(item)}</p>
                                </div>
                                {item.dsaAnalysisSummary ? (
                                  <div>
                                    <p className="text-xs font-semibold text-secondary-text">DSA 增强摘要</p>
                                    <p className="mt-1 text-sm leading-6 text-foreground">{item.dsaAnalysisSummary}</p>
                                  </div>
                                ) : null}
                                <div>
                                  <p className="text-xs font-semibold text-secondary-text">LLM 判断</p>
                                  <p className="mt-1 text-sm leading-6 text-foreground">
                                    {item.llmThesis || llmFallbackText}
                                  </p>
                                  {llmInsightAvailable ? (
                                    <p className="mt-1 text-xs text-secondary-text">
                                      板块 {item.llmSector || '-'} · 主题 {item.llmTheme || '-'} · 置信度 {formatPercent(item.llmConfidence)}
                                    </p>
                                  ) : (
                                    <p className="mt-1 text-xs text-secondary-text">LLM 元数据未返回</p>
                                  )}
                                </div>
                                <div>
                                  <p className="text-xs font-semibold text-secondary-text">风险标签</p>
                                  <p className="mt-1 text-sm text-foreground">
                                    {[...(item.riskFlags || []), ...(item.llmRisks || [])].length
                                      ? [...(item.riskFlags || []), ...(item.llmRisks || [])].join('，')
                                      : '无'}
                                  </p>
                                </div>
                              </div>
                              <div className="space-y-3">
                                <div>
                                  <p className="text-xs font-semibold text-secondary-text">主要因子</p>
                                  <div className="mt-2 grid grid-cols-2 gap-2">
                                    {factors.length > 0 ? (
                                      factors.map(([key, value]) => (
                                        <div key={key} className="rounded-lg border border-border bg-card px-3 py-2">
                                          <span className="block text-xs text-secondary-text">{key}</span>
                                          <span className="text-sm font-semibold text-foreground">{formatNumber(value)}</span>
                                        </div>
                                      ))
                                    ) : (
                                      <span className="text-sm text-secondary-text">无因子明细</span>
                                    )}
                                  </div>
                                </div>
                                <div>
                                  <p className="text-xs font-semibold text-secondary-text">成交额</p>
                                  <p className="mt-1 text-sm text-foreground">{formatAmount(item.amount)}</p>
                                </div>
                                <div>
                                  <p className="text-xs font-semibold text-secondary-text">LLM 关注项</p>
                                  <p className="mt-1 text-sm text-foreground">
                                    {item.llmWatchItems?.length ? item.llmWatchItems.join('，') : llmDegraded ? '未返回（LLM 已降级）' : '无'}
                                  </p>
                                </div>
                                <div>
                                  <p className="text-xs font-semibold text-secondary-text">催化因素</p>
                                  <p className="mt-1 text-sm text-foreground">
                                    {item.llmCatalysts?.length ? item.llmCatalysts.join('，') : llmDegraded ? '未返回（LLM 已降级）' : '无'}
                                  </p>
                                </div>
                                <div>
                                  <p className="text-xs font-semibold text-secondary-text">DSA 新闻</p>
                                  {dsaNews.length > 0 ? (
                                    <ul className="mt-1 space-y-1 text-sm text-foreground">
                                      {dsaNews.slice(0, 3).map((newsItem, newsIndex) => (
                                        <li key={`${item.code}-dsa-news-${newsIndex}`}>
                                          {newsItem.title || newsItem.snippet || '-'}
                                        </li>
                                      ))}
                                    </ul>
                                  ) : (
                                    <p className="mt-1 text-sm text-secondary-text">无</p>
                                  )}
                                </div>
                                {dsaWarnings.length > 0 ? (
                                  <div>
                                    <p className="text-xs font-semibold text-secondary-text">DSA 增强提示</p>
                                    <p className="mt-1 text-sm text-secondary-text">{dsaWarnings.join('，')}</p>
                                  </div>
                                ) : null}
                              </div>
                            </div>
                          </td>
                        </tr>
                      ) : null}
                    </Fragment>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </AppPage>
  );
};

export default StockScreeningPage;
