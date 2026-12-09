import { useCallback, useEffect, useRef, useState } from 'react';
import { isAxiosError } from 'axios';
import { useSearchParams } from 'react-router-dom';
import { Download, FileText, Loader2, Plus, RefreshCw, Trash2 } from 'lucide-react';
import { ReportMarkdownBody } from '../components/report/ReportMarkdownBody';
import { StockAutocomplete } from '../components/StockAutocomplete/StockAutocomplete';
import apiClient from '../api';

interface FundamentalsItem {
  id: string;
  stock_code: string;
  stock_name?: string;
  created_at?: string;
}

const API_BASE = (import.meta.env.VITE_API_BASE_URL as string | undefined) || '';
// 深研报告关联的固定版本入口（issue #124）：/fundamentals?report=fd_{YYYYMMDDHHmm}[_n]
const REPORT_ID_PATTERN = /^fd_\d{12}(_\d+)?$/;

export default function FundamentalsPage() {
  const [query, setQuery] = useState('');
  const [selected, setSelected] = useState<{ code: string; name?: string } | null>(null);
  const [history, setHistory] = useState<FundamentalsItem[]>([]);
  const [detail, setDetail] = useState<{ id: string; markdown: string; stock_name?: string } | null>(null);
  const [generating, setGenerating] = useState(false);
  const inFlight = useRef(false);
  const [refreshing, setRefreshing] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [historyError, setHistoryError] = useState<string | null>(null);
  const [searchParams, setSearchParams] = useSearchParams();
  // URL 请求驱动的固定版本打开：只按 URL 变化加载（选择历史/独立生成不回跳旧版）。
  const lastRequested = useRef<string | null>(null);
  // 选择意图序号（issue #124）：URL 请求、历史选择、生成都算一次选择意图，
  // 开始时递增；只有最新意图的完成结果可写入当前内容——慢的旧 GET/404 不能
  // 盖掉已显示的新结果，慢的生成完成不能覆盖 URL 已指向的其他版本。
  const choiceSeq = useRef(0);
  const beginChoice = useCallback(() => ++choiceSeq.current, []);

  const loadHistory = useCallback(async () => {
    try {
      const res = await apiClient.get<{ data: FundamentalsItem[] }>('/api/v1/fundamentals/reports');
      setHistory(res.data.data || []);
      setHistoryError(null);
    } catch {
      setHistoryError('历史列表刷新失败，请稍后手动刷新；当前显示的报告仍可阅读。');
    }
  }, []);

  useEffect(() => { void loadHistory(); }, [loadHistory]);

  const handleGenerate = useCallback(async (forceRefresh = false) => {
    if (inFlight.current) return;
    if (!selected) { setError('请先选择一只 A 股'); return; }
    inFlight.current = true;
    const seq = beginChoice();
    setError(null); setNotice(null); setGenerating(true); setRefreshing(forceRefresh);
    try {
      const res = await apiClient.post<{ report_id: string | null; markdown: string; status: string }>(
        `/api/v1/fundamentals/generate?stock_code=${encodeURIComponent(selected.code)}&stock_name=${encodeURIComponent(selected.name || '')}&force_refresh=${forceRefresh}`,
        undefined, { timeout: 330000 },
      );
      if (seq !== choiceSeq.current) return;
      if (res.data.report_id) {
        setDetail({ id: res.data.report_id, markdown: res.data.markdown });
        // URL 仍指向其他版本（如深研关联的历史固定入口）时清掉，避免刷新后
        // 落到那个遗留版本（乃至 404）而不是刚生成的新报告。
        if (searchParams.get('report')) setSearchParams({}, { replace: true });
        if (res.data.status === 'partial') setNotice('已保存部分报告，未完成章节及数据缺口请查看正文；本次不会自动重试。');
        else if (forceRefresh) setNotice('新报告已保存，历史报告保留；数据完整度以财务品质说明为准。');
      } else {
        setError('报告保存失败，已有报告保留。');
      }
    } catch (e: unknown) {
      if (seq !== choiceSeq.current) return;
      const clientTimeout = isAxiosError(e) && !e.response
        && (e.code === 'ECONNABORTED' || e.code === 'ETIMEDOUT');
      setError(clientTimeout
        ? '本次等待已结束，后台可能仍在生成或已保存报告，请查看或稍后刷新历史；操作不会自动重试。'
        : e instanceof Error ? `${e.message}；可查看历史列表确认是否已保存新版本，操作不会自动重试。` : '生成失败，已有报告保留。');
    } finally {
      await loadHistory();
      setGenerating(false);
      setRefreshing(false);
      inFlight.current = false;
    }
  }, [selected, loadHistory, beginChoice, searchParams, setSearchParams]);

  const handleSelect = useCallback(async (id: string) => {
    const seq = beginChoice();
    try {
      const res = await apiClient.get<{ data: { markdown: string; stock_name?: string } }>(
        `/api/v1/fundamentals/reports/${id}`,
      );
      if (seq !== choiceSeq.current) return;
      setDetail({ id, markdown: res.data.data.markdown, stock_name: res.data.data.stock_name });
    } catch (e: unknown) {
      if (seq !== choiceSeq.current) return;
      if (isAxiosError(e) && e.response?.status === 404) {
        // 深研关联的版本已删除或不可读：回到基本面模块默认视图，保留历史入口
        setError('该版本已删除或不可用，已回到基本面分析模块；可从历史列表选择其他版本或重新生成。');
        setSearchParams({}, { replace: true });
      } else {
        setError(e instanceof Error ? `报告读取失败：${e.message}；可从历史列表重新选择。` : '报告读取失败，可从历史列表重新选择。');
      }
      setDetail(null);
    }
  }, [beginChoice, setSearchParams]);

  // 深研报告关联的固定版本入口：URL report 参数变化时直达该版本
  // （未登录由全局守卫回跳，登录后仍回到本页同一版本）
  const requestedReport = searchParams.get('report');
  useEffect(() => {
    if (requestedReport === lastRequested.current) return;
    lastRequested.current = requestedReport;
    if (requestedReport && REPORT_ID_PATTERN.test(requestedReport)) {
      void handleSelect(requestedReport);
    }
  }, [requestedReport, handleSelect]);

  const handleDelete = useCallback(async (id: string) => {
    await apiClient.delete(`/api/v1/fundamentals/reports/${id}`);
    await loadHistory();
    if (detail?.id === id) setDetail(null);
  }, [loadHistory, detail]);

  return (
    <div className="mx-auto flex min-h-[calc(100vh-5rem)] w-full max-w-6xl gap-4 px-4">
      <aside className="sticky top-4 hidden w-64 flex-shrink-0 self-start rounded-[1.25rem] border border-white/8 bg-card/82 p-3 md:block">
        <div className="mb-2 flex items-center justify-between">
          <h2 className="text-sm font-semibold uppercase tracking-[0.2em] text-cyan">历史报告</h2>
          <button onClick={() => void loadHistory()} aria-label="刷新"><RefreshCw className="h-4 w-4" /></button>
        </div>
        {history.length === 0 && <p className="p-2 text-xs text-muted-text">暂无报告</p>}
        {history.map((h) => (
          <div key={h.id} className="group mb-1 flex items-center rounded-lg p-2 hover:bg-white/5">
            <button className="min-w-0 flex-1 text-left" onClick={() => void handleSelect(h.id)}>
              <div className="truncate text-sm">{h.stock_name || h.stock_code}</div>
              <div className="text-xs text-muted-text">{h.stock_code} · {(h.created_at || '').slice(0, 16).replace('T', ' ')}</div>
            </button>
            <button className="opacity-0 group-hover:opacity-100" onClick={() => void handleDelete(h.id)} aria-label="删除">
              <Trash2 className="h-3.5 w-3.5 text-muted-text hover:text-red-400" />
            </button>
          </div>
        ))}
      </aside>

      <main className="min-w-0 flex-1">
        <header className="mb-4 space-y-3">
          <div className="flex items-center gap-2">
            <FileText className="h-6 w-6 text-cyan" />
            <h1 className="text-2xl font-bold">基本面分析</h1>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <div className="min-w-[240px] flex-1">
              <StockAutocomplete
                value={query}
                onChange={setQuery}
                onSubmit={(code, name) => { setSelected({ code, name }); setQuery(name ? `${name} ${code}` : code); setError(null); }}
                placeholder="输入 A 股代码或名称（如 600519 / 贵州茅台）"
                disabled={generating}
              />
            </div>
            <button
              onClick={() => void handleGenerate()}
              disabled={generating}
              className="inline-flex h-11 items-center gap-2 rounded-xl bg-cyan px-5 text-sm font-semibold text-black hover:bg-cyan/90 disabled:opacity-60"
            >
              {generating ? <Loader2 className="h-4 w-4 animate-spin" /> : <Plus className="h-4 w-4" />}
              {generating ? '生成中...' : '生成报告'}
            </button>
            <button
              onClick={() => void handleGenerate(true)}
              disabled={generating || !selected}
              className="inline-flex h-11 items-center gap-2 rounded-xl border border-cyan/40 px-4 text-sm text-cyan hover:bg-cyan/10 disabled:opacity-60"
            >
              <RefreshCw className={`h-4 w-4 ${refreshing ? 'animate-spin' : ''}`} />
              {refreshing ? '刷新财务数据中...' : '刷新数据并生成新报告'}
            </button>
          </div>
          <p className="text-xs text-muted-text">普通生成复用当天最新报告。显式刷新重取所选股票的财务数据，并保留历史版本。</p>
          {error && <p className="text-sm text-red-400">{error}</p>}
          {notice && <p className="text-sm text-cyan" role="status">{notice}</p>}
          {historyError && <p className="text-sm text-amber-400" role="status">{historyError}</p>}
        </header>

        <div className="rounded-[1.25rem] border border-white/8 bg-card/82 p-5">
          {generating && (
            <div className="flex items-center gap-3 py-16 text-secondary-text">
              <Loader2 className="h-5 w-5 animate-spin text-cyan" />
              <span>正在取数并研究业务画像，随后生成板块与财务分析；未完成章节会标明原因。</span>
            </div>
          )}
          {!generating && !detail && (
            <div className="py-16 text-center text-muted-text">
              <FileText className="mx-auto mb-3 h-10 w-10 opacity-40" />
              <p>输入股票，生成经营模式/主营产品/行业地位/龙头对比的详细基本面报告</p>
            </div>
          )}
          {detail && !generating && (
            <div className="space-y-3">
              <div className="flex items-center gap-2">
                <a
                  className="inline-flex items-center gap-1.5 rounded-lg border border-white/10 px-3 py-1.5 text-sm text-secondary-text hover:bg-white/5"
                  href={`${API_BASE}/api/v1/fundamentals/reports/${detail.id}/markdown?download=1`}
                  download
                >
                  <Download className="h-4 w-4" /> 下载 Markdown
                </a>
                <a
                  className="inline-flex items-center gap-1.5 rounded-lg border border-white/10 px-3 py-1.5 text-sm text-secondary-text hover:bg-white/5"
                  href={`${API_BASE}/api/v1/fundamentals/reports/${detail.id}/markdown`}
                  target="_blank"
                  rel="noreferrer"
                >
                  <FileText className="h-4 w-4" /> 查看原文件
                </a>
              </div>
              <ReportMarkdownBody content={detail.markdown} className="deep-research-prose" />
            </div>
          )}
        </div>
      </main>
    </div>
  );
}
