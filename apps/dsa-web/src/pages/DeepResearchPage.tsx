import { useCallback, useEffect, useState } from 'react';
import {
  FileText,
  FileJson,
  Download,
  Copy,
  RefreshCw,
  Trash2,
  AlertTriangle,
  X,
  ChevronDown,
  Plus,
  Loader2,
} from 'lucide-react';
import { StockAutocomplete } from '../components/StockAutocomplete/StockAutocomplete';
import { ReportMarkdownBody } from '../components/report/ReportMarkdownBody';
import { useDeepResearch, DUAL_TRACK_DIMS, ACTIVE_DUAL_TRACK_DIMS } from '../hooks/useDeepResearch';
import {
  deepResearchApi,
  type DeepResearchGuardrailEvent,
  type DeepResearchReportItem,
  type DeepResearchReportDetail,
} from '../api/deepResearch';
import { cn } from '../utils/cn';

interface SelectedStock {
  code: string;
  name?: string;
}

/** 双轨引擎维度产物的本地视图（新生成报告来自 done 事件，历史报告来自 /dims 端点） */
interface DimsInfo {
  dimensions: Record<string, unknown>;
  guardrailEvents: DeepResearchGuardrailEvent[];
  dimsDegraded: string[];
  dimsSkipped: string[];
}

function skippedFromDimensions(
  dimensions: Record<string, unknown> | undefined,
): string[] {
  if (!dimensions) return [];
  return Object.entries(dimensions)
    .filter(([, v]) => (v as { status?: string })?.status === 'skipped')
    .map(([k]) => k);
}

const dimName = (id: string) => DUAL_TRACK_DIMS.find((dim) => dim.id === id)?.label ?? (id || '报告生成');

const DIM_ID_SET = new Set(DUAL_TRACK_DIMS.map((d) => d.id));

function isDualTrackDetail(detail: DeepResearchReportDetail | null): boolean {
  return detail?.engine === 'dual_track';
}

/** 历史列表项是否双轨报告（missing_layers 全部为空或维度 id；列表无 engine 字段，此为启发式） */
function isDualTrackItem(item: DeepResearchReportItem): boolean {
  const ml = item.missing_layers;
  return Array.isArray(ml) && ml.every((x) => DIM_ID_SET.has(x));
}

/**
 * A股深度投研报告页面（表单流：输入股票 → SSE 生成 → 报告展示 + PDF + 历史）。
 *
 * 布局参考 SupplyChainChatPage 双栏：左栏历史报告列表（desktop w-64 / mobile Drawer），
 * 右栏表单 + 报告/进度/错误。
 *
 * 交互：StockAutocomplete 选中联想项即记录 selectedStock（不立即生成），
 * 用户点"生成报告"按钮才触发 generate（避免误触）。
 */
export function DeepResearchPage() {
  const [query, setQuery] = useState('');
  const [selectedStock, setSelectedStock] = useState<SelectedStock | null>(null);
  const [inputError, setInputError] = useState<string | null>(null);
  const [history, setHistory] = useState<DeepResearchReportItem[]>([]);
  const [historyLoading, setHistoryLoading] = useState(false);
  const [currentDetail, setCurrentDetail] = useState<DeepResearchReportDetail | null>(null);
  const [pdfLoading, setPdfLoading] = useState(false);
  const [sidebarOpen, setSidebarOpen] = useState(false);

  const { status, progressSteps, report, reportId, error, dimStatuses, dualTrack, generate, cancel, reset } =
    useDeepResearch();

  const [dimsInfo, setDimsInfo] = useState<DimsInfo | null>(null);
  // 分析范围：维度子集（默认全选；非全选时传 dims，后端自动补依赖闭包）。
  // issue #64：默认选择集 = 当前 18 项活动维度（退役维度不再参与新报告）。
  const [selectedDims, setSelectedDims] = useState<string[]>(ACTIVE_DUAL_TRACK_DIMS.map((d) => d.id));
  const [forceRefresh, setForceRefresh] = useState(false);

  const isGenerating = status === 'generating' || status === 'cancelling';

  // 当前展示的维度信息：新生成报告用 done 事件字段，历史报告用 dimsInfo
  const effectiveDims: DimsInfo | null = isDualTrackDetail(report)
    ? {
        dimensions: dualTrack.dimensions ?? {},
        guardrailEvents: dualTrack.guardrailEvents,
        dimsDegraded: dualTrack.dimsDegraded,
        dimsSkipped: skippedFromDimensions(dualTrack.dimensions),
      }
    : dimsInfo;

  const dimsOkCount = effectiveDims
    ? Object.values(effectiveDims.dimensions).filter((dim) => typeof dim === 'object' && dim !== null && 'status' in dim && dim.status === 'ok').length
    : 0;

  // 完成计数可靠性按报告自身保存范围全量校验（issue #64：含 ownership 的历史
  // 19 项 payload 按历史全集校验，否则按当前 18 项全集校验；子集报告本就含
  // skipped 占位，残缺 fragment 不构成可靠计数）。
  const reliableCounts =
    effectiveDims &&
    (() => {
      const keys = Object.keys(effectiveDims.dimensions);
      if (keys.length === 0) return false;
      const expected = keys.includes('ownership') ? DUAL_TRACK_DIMS : ACTIVE_DUAL_TRACK_DIMS;
      return expected.every(({ id }) => {
        const dim = effectiveDims.dimensions[id];
        return typeof dim === 'object' && dim !== null && 'status' in dim && ['ok', 'degraded', 'skipped'].includes(String(dim.status));
      });
    })();

  const loadHistory = useCallback(async () => {
    setHistoryLoading(true);
    try {
      const items = await deepResearchApi.getReports(50);
      setHistory(items);
    } catch {
      // 历史加载失败不阻塞主流程
    } finally {
      setHistoryLoading(false);
    }
  }, []);

  useEffect(() => {
    loadHistory();
    // 每日分析摘要卡跳页携带 ?code=&name=：预填并自动生成一次
    const params = new URLSearchParams(window.location.search);
    const code = params.get('code');
    if (code) {
      const name = params.get('name') || '';
      setSelectedStock({ code, name });
      setQuery(name ? `${name} ${code}` : code);
      window.history.replaceState({}, '', window.location.pathname);
      void generate(code, name || undefined);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // 生成完成后刷新历史列表
  useEffect(() => {
    if ((status === 'done' || status === 'cancelled') && reportId) {
      loadHistory();
    }
  }, [status, reportId, loadHistory]);

  const handleSubmit = useCallback(() => {
    if (!selectedStock) {
      setInputError('请先选择一只 A 股');
      return;
    }
    setInputError(null);
    setCurrentDetail(null);
    setDimsInfo(null);
    reset();
    // 全选 = 当前 18 项活动维度全选（不发 dims，后端默认全量语义一致）
    const allSelected = selectedDims.length === ACTIVE_DUAL_TRACK_DIMS.length;
    void generate(selectedStock.code, selectedStock.name, {
      dims: allSelected ? undefined : selectedDims,
      forceRefresh: forceRefresh || undefined,
    });
  }, [selectedStock, generate, reset, selectedDims, forceRefresh]);

  const handleSelectHistory = useCallback(
    async (id: string) => {
      try {
        const [detail, dims] = await Promise.all([
          deepResearchApi.getReport(id),
          deepResearchApi.getDims(id),
        ]);
        setCurrentDetail(detail);
        setDimsInfo(
          dims
            ? {
                dimensions: dims.dimensions || {},
                guardrailEvents: dims.guardrail_events || [],
                dimsDegraded: Object.entries(dims.dimensions || {})
                  .filter(([, v]) => (v as { status?: string })?.status === 'degraded')
                  .map(([k]) => k),
                dimsSkipped: skippedFromDimensions(dims.dimensions),
              }
            : null,
        );
        reset();
        setSidebarOpen(false);
      } catch {
        // ignore
      }
    },
    [reset],
  );

  const handleDownloadDimsJson = useCallback(async (id: string) => {
    const dims = await deepResearchApi.getDims(id);
    if (!dims) {
      window.alert('该报告无维度产物（legacy 引擎报告）');
      return;
    }
    const blob = new Blob([JSON.stringify(dims, null, 2)], {
      type: 'application/json;charset=utf-8',
    });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `${id}_dims.json`;
    a.click();
    URL.revokeObjectURL(url);
  }, []);

  const handleDelete = useCallback(
    async (id: string) => {
      try {
        await deepResearchApi.deleteReport(id);
        await loadHistory();
        if (currentDetail?.id === id) {
          setCurrentDetail(null);
          setDimsInfo(null);
        }
      } catch {
        // ignore
      }
    },
    [loadHistory, currentDetail],
  );

  const handleDownloadPdf = useCallback(async (id: string) => {
    setPdfLoading(true);
    try {
      await deepResearchApi.downloadPdf(id);
    } catch (e) {
      const msg = e instanceof Error ? e.message : 'PDF 下载失败';
      window.alert(msg);
    } finally {
      setPdfLoading(false);
    }
  }, []);

  const handleCopy = useCallback((markdown: string) => {
    void navigator.clipboard.writeText(markdown);
  }, []);

  // 展示的报告：生成结果优先，否则历史选中
  const displayReport = report || currentDetail;
  const displayId = displayReport?.id;
  // 子报告链接只来自后端确认的实际产物（issue #64：dimensions JSON 条目不是文件；
  // available_dim_reports 缺失/空 = 不推测链接，无已知产物时不回退全目录）
  const availableDimLinks = (displayReport?.available_dim_reports ?? []).filter((id) => DIM_ID_SET.has(id));
  // 正文子报告入口与顶部 chips 同一事实源（available_dim_reports 实际产物；
  // 缺失清单按顶部现有规则处理为不可用，不推测放行）。只降级当前报告
  // 准确生成路径的锚点：其它报告 id、外部域名同路径、非生成路径形态与
  // 代码内容全部保留原样。
  const currentDimPathPrefix = displayId ? `/api/v1/deep-research/reports/${displayId}/dims/` : null;
  const isDimLinkUnavailable = useCallback(
    (href: string | undefined): boolean => {
      if (!currentDimPathPrefix || !href || !href.startsWith(currentDimPathPrefix)) return false;
      const match = href.slice(currentDimPathPrefix.length).match(/^([a-z_]+)(?:\?|#|$)/);
      if (!match) return false;
      return !(displayReport?.available_dim_reports ?? []).includes(match[1]);
    },
    [currentDimPathPrefix, displayReport?.available_dim_reports],
  );
  const showReport =
    !!displayReport && !!displayReport.markdown && !isGenerating && status !== 'error';

  const sidebarContent = (
    <div className="flex h-full flex-col">
      <div className="flex items-center justify-between border-b border-white/5 bg-white/2 p-3.5">
        <h2 className="text-sm font-semibold uppercase tracking-[0.2em] text-cyan">
          历史报告
        </h2>
        <button
          type="button"
          onClick={loadHistory}
          className="text-muted-text transition-colors hover:text-secondary-text"
          aria-label="刷新历史报告"
        >
          <RefreshCw className={cn('h-4 w-4', historyLoading && 'animate-spin')} aria-hidden="true" />
        </button>
      </div>
      <div className="flex-1 overflow-y-auto p-2">
        {historyLoading && history.length === 0 && (
          <div className="p-4 text-center text-sm text-muted-text">加载中...</div>
        )}
        {!historyLoading && history.length === 0 && (
          <div className="p-4 text-center text-sm text-muted-text">暂无历史报告</div>
        )}
        {history.map((item) => (
          <button
            key={item.id}
            onClick={() => handleSelectHistory(item.id)}
            className={cn(
              'group mb-1 flex w-full items-start justify-between rounded-lg p-2.5 text-left transition-colors hover:bg-white/5',
              currentDetail?.id === item.id && 'bg-white/8',
            )}
          >
            <div className="min-w-0 flex-1">
              <div className="truncate text-sm font-medium text-foreground">
                {item.stock_name || item.stock_code}
              </div>
              <div className="mt-0.5 truncate text-xs text-muted-text">
                {item.stock_code} · {item.created_at?.slice(0, 16).replace('T', ' ')}
              </div>
              {isDualTrackItem(item) ? (
                <span className="mt-1 inline-block rounded bg-cyan/15 px-1.5 py-0.5 text-[10px] text-cyan">
                  {item.status === 'partial' ? '部分可用' : '双轨报告'}
                </span>
              ) : (
                item.status === 'partial' && (
                  <span className="mt-1 inline-block rounded bg-amber-500/15 px-1.5 py-0.5 text-[10px] text-amber-400">
                    不完整
                  </span>
                )
              )}
            </div>
            <span
              role="button"
              tabIndex={0}
              onClick={(e) => {
                e.stopPropagation();
                void handleDelete(item.id);
              }}
              onKeyDown={(e) => {
                if (e.key === 'Enter' || e.key === ' ') {
                  e.stopPropagation();
                  void handleDelete(item.id);
                }
              }}
              aria-label={`删除历史报告：${item.stock_name || item.stock_code || item.id}`}
              className="ml-2 flex-shrink-0 rounded p-1 text-muted-text opacity-0 transition-opacity hover:text-red-400 group-hover:opacity-100"
            >
              <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
            </span>
          </button>
        ))}
      </div>
    </div>
  );

  return (
    <div className="flex min-h-[calc(100vh-5rem)] w-full min-w-0 gap-4 sm:min-h-[calc(100vh-5.5rem)] lg:min-h-[calc(100vh-2rem)]">
      {/* 左栏：desktop 历史列表 */}
      <div className="sticky top-3 hidden max-h-[calc(100vh-1.5rem)] w-64 flex-shrink-0 flex-col overflow-hidden rounded-[1.25rem] border border-white/8 bg-card/82 shadow-soft-card self-start sm:top-4 sm:max-h-[calc(100vh-2rem)] md:flex">
        {sidebarContent}
      </div>

      {/* 左栏：mobile Drawer */}
      {sidebarOpen && (
        <div className="fixed inset-0 z-40 md:hidden" onClick={() => setSidebarOpen(false)}>
          <div className="absolute inset-0 bg-black/50" />
          <div
            className="absolute bottom-0 left-0 top-0 flex w-72 flex-col overflow-hidden border-r border-white/10 bg-card/95 shadow-2xl"
            onClick={(e) => e.stopPropagation()}
          >
            {sidebarContent}
          </div>
        </div>
      )}

      {/* 右栏：主区 */}
      <div className="flex min-w-0 flex-1 flex-col">
        <header className="mb-4 flex-shrink-0 space-y-3">
          <div className="flex items-center gap-2">
            <button
              onClick={() => setSidebarOpen(true)}
              className="rounded-lg border border-white/10 p-1.5 text-muted-text hover:text-secondary-text md:hidden"
              aria-label="历史报告"
            >
              <ChevronDown className="h-4 w-4 rotate-90" />
            </button>
            <FileText className="h-6 w-6 text-cyan" />
            <h1 className="text-2xl font-bold text-foreground">A股深度投研报告</h1>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <div className="min-w-[240px] flex-1">
              <StockAutocomplete
                value={query}
                onChange={setQuery}
                onSubmit={(code, name) => {
                  // 选中联想项或回车：记录选中股票（不立即生成，由按钮触发）
                  setSelectedStock({ code, name });
                  setQuery(name ? `${name} ${code}` : code);
                  setInputError(null);
                }}
                placeholder="输入 A 股代码或名称（如 600519 / 贵州茅台）"
                disabled={isGenerating}
              />
            </div>
            <button
              onClick={handleSubmit}
              disabled={isGenerating}
              className="inline-flex h-11 items-center gap-2 rounded-xl bg-cyan px-5 text-sm font-semibold text-black transition-colors hover:bg-cyan/90 disabled:cursor-not-allowed disabled:opacity-60"
            >
              {isGenerating ? (
                <Loader2 className="h-4 w-4 animate-spin" />
              ) : (
                <Plus className="h-4 w-4" />
              )}
              {isGenerating ? '生成中...' : '生成报告'}
            </button>
            {isGenerating && (
              <button
                onClick={cancel}
                disabled={status === 'cancelling'}
                className="inline-flex h-11 items-center gap-1.5 rounded-xl border border-white/10 px-3 text-sm text-muted-text hover:text-secondary-text"
              >
                <X className="h-4 w-4" /> {status === 'cancelling' ? '正在取消…' : '取消'}
              </button>
            )}
          </div>
          {inputError && <p className="text-sm text-red-400">{inputError}</p>}
          <details className="rounded-lg border border-white/8 bg-white/2 px-3 py-2">
            <summary className="cursor-pointer text-xs text-muted-text hover:text-secondary-text">
              分析范围：自选维度生成（默认全选；未选维度跳过计算，依赖维度自动补齐）
            </summary>
            <div className="mt-2 space-y-2">
              <div className="flex flex-wrap gap-1.5">
                {(
                  [
                    { label: `全部（${ACTIVE_DUAL_TRACK_DIMS.length} 维）`, dims: ACTIVE_DUAL_TRACK_DIMS.map((d) => d.id) },
                    {
                      label: '快速版（无情报/产业链探索）',
                      dims: ACTIVE_DUAL_TRACK_DIMS.map((d) => d.id).filter((x) => x !== 'intel' && x !== 'supply_chain'),
                    },
                    {
                      label: '长线投研（五段式+探索）',
                      dims: ['supply_chain', 'intel', 'six_dim', 'bayesian', 'scenarios', 'conclusion'],
                    },
                    {
                      label: '仅规则（零探索）',
                      dims: ['data', 'phase', 'history', 'six_dim', 'bayesian', 'scenarios'],
                    },
                  ] as { label: string; dims: string[] }[]
                ).map((preset) => (
                  <button
                    key={preset.label}
                    type="button"
                    onClick={() => setSelectedDims(preset.dims)}
                    className="rounded border border-white/10 px-2 py-0.5 text-[11px] text-muted-text hover:border-cyan/40 hover:text-cyan"
                  >
                    {preset.label}
                  </button>
                ))}
              </div>
              <div className="flex flex-wrap gap-x-3 gap-y-1">
                {ACTIVE_DUAL_TRACK_DIMS.map((d) => (
                  <label key={d.id} className="inline-flex items-center gap-1 text-xs text-secondary-text">
                    <input
                      type="checkbox"
                      checked={selectedDims.includes(d.id)}
                      onChange={(e) =>
                        setSelectedDims((prev) =>
                          e.target.checked ? [...prev, d.id] : prev.filter((x) => x !== d.id),
                        )
                      }
                      className="accent-cyan"
                    />
                    {d.label}
                  </label>
                ))}
              </div>
              <label className="inline-flex items-center gap-1.5 text-xs text-muted-text">
                <input
                  type="checkbox"
                  checked={forceRefresh}
                  onChange={(e) => setForceRefresh(e.target.checked)}
                  className="accent-cyan"
                />
                强制刷新（跳过维度缓存，重新研究）
              </label>
            </div>
          </details>
        </header>

        <div className="rounded-[1.25rem] border border-white/8 bg-card/82 p-5 shadow-soft-card">
          {/* 生成中 */}
          {isGenerating && (
            <div className="space-y-4">
              <div className="flex items-center gap-3 text-secondary-text">
                <Loader2 className="h-5 w-5 animate-spin text-cyan" />
                <span>{status === 'cancelling' ? '正在停止后续研究并保留有效资料；在途工作结束后完成取消。' : '正在生成深度投研报告。关闭页面后仍会继续，可稍后到历史记录查看。'}</span>
              </div>
              {/* 双轨维度徽章进度（issue #64：新报告进度 = 当前 18 项活动维度） */}
              <div className="flex flex-wrap gap-1.5">
                {ACTIVE_DUAL_TRACK_DIMS.map((d) => {
                  const st = dimStatuses[d.id] ?? 'pending';
                  return (
                    <span
                      key={d.id}
                      className={cn(
                        'inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[11px]',
                        st === 'ok' && 'border-emerald-500/30 bg-emerald-500/10 text-emerald-400',
                        st === 'degraded' &&
                          'border-amber-500/30 bg-amber-500/10 text-amber-400',
                        st === 'running' && 'border-cyan/30 bg-cyan/10 text-cyan',
                        st === 'queued' && 'border-cyan/15 bg-white/2 text-muted-text',
                        st === 'pending' && 'border-white/10 bg-white/2 text-muted-text',
                        st === 'skipped' && 'border-dashed border-white/15 bg-white/2 text-muted-text/60 line-through',
                      )}
                    >
                      {st === 'running' && <Loader2 className="h-3 w-3 animate-spin" aria-hidden="true" />}
                      {st === 'ok' && <span aria-hidden="true">✓</span>}
                      {st === 'degraded' && <AlertTriangle className="h-3 w-3" aria-hidden="true" />}
                      {d.label}{st === 'queued' ? ' · 等待模型' : ''}
                    </span>
                  );
                })}
              </div>
              <details className="rounded-lg border border-white/8 bg-white/2 p-3" open>
                <summary className="cursor-pointer text-sm font-medium text-muted-text">
                  最近步骤（{progressSteps.length}）
                </summary>
                <div className="mt-2 max-h-60 space-y-1 overflow-y-auto text-xs text-muted-text">
                  {progressSteps.map((s, i) => (
                    <div key={i} className="flex items-center gap-2">
                      <span className="text-cyan/60">›</span>
                      <span>
                        {s.type === 'thinking' && s.message}
                        {s.type === 'tool_start' && `调用工具：${s.display_name || s.tool}`}
                        {s.type === 'tool_done' && `完成：${s.display_name || s.tool}`}
                        {s.type === 'generating' && s.message}
                        {s.type === 'dim_queued' && `等待研究：${dimName(s.dim || '')}`}
                        {s.type === 'model_queued' && `等待模型额度：${dimName(s.dim || '')}`}
                        {s.type === 'model_start' && `模型正在研究：${dimName(s.dim || '')}`}
                        {s.type === 'model_done' && `模型请求结束：${dimName(s.dim || '')}`}
                        {s.type === 'dim_start' && `开始研究：${dimName(s.dim || '')}`}
                        {s.type === 'dim_done' &&
                          `${dimName(s.dim || '')}：${s.status === 'degraded' ? '已有结果待补充' : s.status === 'skipped' ? '本次未选' : '本节完成'}`}
                      </span>
                    </div>
                  ))}
                </div>
              </details>
            </div>
          )}

          {status === 'cancelled' && !report?.markdown && (
            <p className="py-8 text-center text-secondary-text">本次生成已取消，尚未形成可保存的有效资料。</p>
          )}
          {isGenerating && error && <p role="alert" className="text-sm text-amber-400">{error}</p>}
          {/* 错误 */}
          {status === 'error' && (
            <div className="flex flex-col items-center justify-center gap-3 py-16 text-center">
              <AlertTriangle className="h-10 w-10 text-amber-400" />
              <p className="max-w-md text-secondary-text">{error}</p>
              <button
                onClick={handleSubmit}
                className="inline-flex items-center gap-2 rounded-lg bg-cyan px-4 py-2 text-sm font-semibold text-black hover:bg-cyan/90"
              >
                <RefreshCw className="h-4 w-4" /> 重试
              </button>
            </div>
          )}

          {/* 空状态 */}
          {status === 'idle' && !showReport && (
            <div className="flex flex-col items-center justify-center gap-3 py-16 text-center text-muted-text">
              <FileText className="h-10 w-10 opacity-40" />
              <p>输入 A 股代码或名称，生成机构级深度投研报告</p>
              <p className="text-xs">双轨结构：短线六件套 × 长线五段式，六维评分锚 + 规则决策护栏</p>
            </div>
          )}

          {/* 报告展示 */}
          {showReport && displayReport && (
            <div className="space-y-3">
              {!effectiveDims && displayReport.missing_layers && displayReport.missing_layers.length > 0 && (
                <div className="flex items-center gap-2 rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-sm text-amber-300">
                  <AlertTriangle className="h-4 w-4 flex-shrink-0" />
                  <span>
                    以下章节待补充，请结合已取得的资料阅读：{displayReport.missing_layers.map(dimName).join('、')}
                  </span>
                </div>
              )}
              {/* 双轨报告：维度完成度 + 护栏事件折叠区 */}
              {effectiveDims && (
                <div className="space-y-2">
                  <div className="flex flex-wrap items-center gap-2 text-xs">
                    <span className="rounded bg-cyan/15 px-2 py-0.5 text-cyan">
                      {reliableCounts ? `本次研究：正常 ${dimsOkCount} 项 · 未完整完成 ${effectiveDims.dimsDegraded.length} 项 · 主动未选 ${effectiveDims.dimsSkipped.length} 项` : '历史章节状态记录不完整，完成计数不可用'}
                    </span>
                    {dualTrack.cacheHit && (
                      <span className="rounded bg-emerald-500/15 px-2 py-0.5 text-emerald-400">
                        📦 今日缓存命中
                      </span>
                    )}
                    {effectiveDims.dimsDegraded.length > 0 && (
                      <span className="rounded bg-amber-500/15 px-2 py-0.5 text-amber-400">
                        待补充：{effectiveDims.dimsDegraded.map(dimName).join('、')}
                      </span>
                    )}
                    {effectiveDims.dimsSkipped.length > 0 && (
                      <span className="rounded bg-white/8 px-2 py-0.5 text-muted-text">
                        未选：{effectiveDims.dimsSkipped.length} 维
                      </span>
                    )}
                    <span className="rounded bg-white/8 px-2 py-0.5 text-muted-text">
                      结论限制 {effectiveDims.guardrailEvents.length} 条
                    </span>
                    <span className="text-muted-text">
                      生成时间：{displayReport.created_at?.slice(0, 16).replace('T', ' ') ?? '见报告头部'}
                    </span>
                  </div>
                  <p className="text-xs text-muted-text">章节状态表示本次研究进度，不代表数据准确率或股票质量。各项资料的来源与核验状态见正文。</p>
                  {effectiveDims.guardrailEvents.length > 0 && (
                    <details className="rounded-lg border border-amber-500/20 bg-amber-500/5 p-3">
                      <summary className="cursor-pointer text-sm font-medium text-amber-300">
                        结论限制详情（{effectiveDims.guardrailEvents.length}）
                      </summary>
                      <div className="mt-2 overflow-x-auto text-xs">
                        <table className="w-full text-left">
                          <thead>
                            <tr className="text-muted-text">
                              <th className="py-1 pr-3">规则</th>
                              <th className="py-1 pr-3">维度</th>
                              <th className="py-1 pr-3">处置</th>
                              <th className="py-1">理由</th>
                            </tr>
                          </thead>
                          <tbody>
                            {effectiveDims.guardrailEvents.map((e, i) => (
                              <tr key={i} className="border-t border-white/5 text-secondary-text">
                                <td className="py-1 pr-3 font-mono">{e.rule_id}</td>
                                <td className="py-1 pr-3">{dimName(e.dim)}</td>
                                <td className="py-1 pr-3">{e.action}</td>
                                <td className="py-1">{e.reason}</td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      </div>
                    </details>
                  )}
                </div>
              )}
              {/* 逐维度子报告：仅列出后端确认实际存在的产物（含历史 ownership），直接查看（新标签页）/ 下载 */}
              {displayId && availableDimLinks.length > 0 && (
                <div className="flex flex-wrap items-center gap-1.5">
                  <span className="text-[11px] text-muted-text">子报告：</span>
                  {availableDimLinks.map((id) => (
                    <span key={id} className="inline-flex items-center gap-0.5">
                      <a
                        href={deepResearchApi.dimReportUrl(displayId, id)}
                        target="_blank"
                        rel="noreferrer"
                        className="rounded border border-white/10 px-1.5 py-0.5 text-[11px] text-muted-text transition-colors hover:border-cyan/40 hover:text-cyan"
                      >
                        {dimName(id)}
                      </a>
                      <a
                        href={`${deepResearchApi.dimReportUrl(displayId, id)}?download=1`}
                        download
                        aria-label={`下载${dimName(id)}子报告`}
                        className="rounded px-0.5 text-[11px] text-muted-text/50 transition-colors hover:text-cyan"
                      >
                        ⬇
                      </a>
                    </span>
                  ))}
                </div>
              )}
              <div className="flex flex-wrap items-center gap-2">
                {displayId && (
                  <button
                    onClick={() => handleDownloadPdf(displayId)}
                    disabled={pdfLoading}
                    className="inline-flex items-center gap-1.5 rounded-lg border border-white/10 px-3 py-1.5 text-sm text-secondary-text hover:bg-white/5 disabled:opacity-60"
                  >
                    {pdfLoading ? (
                      <Loader2 className="h-4 w-4 animate-spin" />
                    ) : (
                      <Download className="h-4 w-4" />
                    )}
                    {pdfLoading ? '生成 PDF...' : '下载 PDF'}
                  </button>
                )}
                {displayId && effectiveDims && (
                  <>
                    <button
                      onClick={() => deepResearchApi.downloadMarkdown(displayId)}
                      className="inline-flex items-center gap-1.5 rounded-lg border border-white/10 px-3 py-1.5 text-sm text-secondary-text hover:bg-white/5"
                    >
                      <Download className="h-4 w-4" /> 下载 Markdown
                    </button>
                    <button
                      onClick={() => handleDownloadDimsJson(displayId)}
                      className="inline-flex items-center gap-1.5 rounded-lg border border-white/10 px-3 py-1.5 text-sm text-secondary-text hover:bg-white/5"
                    >
                      <FileJson className="h-4 w-4" /> 维度 JSON
                    </button>
                  </>
                )}
                <button
                  onClick={() => handleCopy(displayReport.markdown)}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-white/10 px-3 py-1.5 text-sm text-secondary-text hover:bg-white/5"
                >
                  <Copy className="h-4 w-4" /> 复制 Markdown
                </button>
                {report && (
                  <button
                    onClick={handleSubmit}
                    className="inline-flex items-center gap-1.5 rounded-lg border border-white/10 px-3 py-1.5 text-sm text-secondary-text hover:bg-white/5"
                  >
                    <RefreshCw className="h-4 w-4" /> 重新生成
                  </button>
                )}
                {!effectiveDims && displayReport.quality_score != null && (
                  <span className="ml-auto text-xs text-muted-text">
                    结构校验评分：{displayReport.quality_score}/100（非数据准确率）
                  </span>
                )}
              </div>
              <ReportMarkdownBody
                content={displayReport.markdown}
                isLinkUnavailable={isDimLinkUnavailable}
                className="deep-research-prose"
              />
            </div>
          )}
        </div>
      </div>
    </div>
  );
}

export default DeepResearchPage;
