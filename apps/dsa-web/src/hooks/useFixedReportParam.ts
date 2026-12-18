import { useCallback, useEffect, useRef } from 'react';
import { useSearchParams } from 'react-router-dom';
import { isAxiosError } from 'axios';
import apiClient from '../api';

export interface FixedReportHandlers {
  /** 本模块版本 ID 形态（深研固定版本入口的 ID 验证单处共用）。 */
  pattern: RegExp;
  /** 模块 API 路径（如 fundamentals / financial-analysis / sector-analysis）。 */
  apiPath: string;
  /** 模块中文名（404 回退提示共用）。 */
  moduleLabel: string;
  /** 固定版本正文加载成功：URL 与页面展示同一版本。 */
  onLoaded: (id: string, markdown: string, data: Record<string, unknown>) => void;
  /** 打开失败回到模块默认视图（清当前正文；404 额外清 URL 参数）。 */
  onMissing: () => void;
  /** 失败文案落点（各页既有 setError）；传 null 清掉旧错误提示。 */
  onError: (message: string | null) => void;
  /**
   * 非 404 读取失败的可选文案格式化（各页既有 API 错误解析/业务文案——
   * 如板块服务端 500 的「存档文件缺失/不可读」具体原因）；缺省用通用文案。
   */
  formatLoadError?: (error: unknown) => string;
}

/**
 * 深研报告关联的固定版本入口（issue #124/#125，三个专项模块共用同一行为）。
 * URL ?report={id} 变化时直达该版本；未登录由全局守卫回跳，登录后仍回到本页
 * 同一版本。404（版本已删除或不可读）提示并回到模块默认视图；其他读取失败
 * 清掉正文回到默认视图。
 *
 * 选择意图与 URL 变化收敛到同一入口（issue #125 复审）：URL 每次变化（含
 * 清参/浏览器返回）都是一次新的选择意图，在途的旧请求结果全部失效——慢的
 * 旧 GET/404 不能盖掉已显示的新结果；历史选择把 URL 清到普通模块态并同步
 * 意图基准，刷新后落到当前显示的报告或模块默认视图，不回到遗留固定版本。
 *
 * 完成结果还须落在发起意图的浏览器路由上（issue #126 复审）：页面懒加载时
 * history 提交在下一模块挂载/本模块卸载之前，这段窗口里序号仍是最新、组件
 * 未卸载，旧 GET 的 404/旧 POST 的成功回调会用旧 pathname 把用户拉回旧模块
 * ——意图开始时捕获浏览器地址，完成时同步核对（见 intentValid）。
 */
export function useFixedReportParam(options: FixedReportHandlers): {
  beginChoice: () => number;
  /** 意图仍有效：序号是最新意图，且浏览器路由与意图开始时一致（懒加载窗口与卸载都作废完成结果）。 */
  intentValid: (seq: number) => boolean;
  /** 清掉 URL 的固定版本参数并同步意图基准（生成成功后调用，避免刷新落回旧固定入口）。 */
  clearFixedReport: () => void;
  handleSelect: (id: string) => Promise<void>;
} {
  const { pattern, apiPath, moduleLabel, onLoaded, onMissing, onError, formatLoadError } = options;
  const [searchParams, setSearchParams] = useSearchParams();
  // URL 请求驱动的固定版本打开：只按 URL 变化加载；同步更新的基准不重复计意图。
  const lastRequested = useRef<string | null>(null);
  // 选择意图序号：URL 请求/清参、历史选择、生成都算一次选择意图，开始时
  // 递增；只有最新意图的完成结果可写入当前内容。卸载即作废全部在途意图
  // （issue #126 复审：跨模块导航后悬挂的旧 GET/POST 稍后完成，其 404/成功
  // 分支的 setSearchParams 用捕获的旧 pathname 把用户从新模块拉回旧模块；
  // 页面 generate 回调的 clearFixedReport 同一守卫收敛）。重演挂载重置基准，
  // 新挂载按当前 URL 重新对齐意图。
  const choiceSeq = useRef(0);
  // 意图开始时的浏览器路由快照（pathname+search）：App 页面懒加载，history
  // 提交在下一模块挂载/本模块卸载之前——这段窗口里 seq 仍是最新、组件未
  // 卸载，旧请求完成结果会把用户拉回旧模块（真实 Chromium 复现）。浏览器
  // 地址是窗口期唯一同步真相源（BrowserRouter 与路由同步），完成时同步
  // 核对快照与当前地址，不一致即作废。测试路由（MemoryRouter）不推进
  // window.location，退化为纯 seq 守卫（现有行为不变）。
  const intentRoute = useRef('');
  const beginChoice = useCallback(() => {
    intentRoute.current = window.location.pathname + window.location.search;
    return ++choiceSeq.current;
  }, []);
  const intentValid = useCallback(
    (seq: number) => (
      seq === choiceSeq.current
      && intentRoute.current === window.location.pathname + window.location.search
    ),
    [],
  );

  useEffect(() => {
    return () => {
      // 真实卸载（跨模块导航/离开页面）：作废本实例全部在途意图并清基准。
      // StrictMode 挂载重演同样经过本清理——第二轮挂载的 URL effect 因基准
      // 已清会按当前 URL 重新对齐（重演各请求一次，生产无重演不受影响）。
      // eslint-disable-next-line react-hooks/exhaustive-deps -- 清理时读到的就是最新值：卸载即对全部在途意图递增作废
      ++choiceSeq.current;
      lastRequested.current = null;
    };
  }, []);

  const handleSelect = useCallback(async (id: string) => {
    // URL 与显示一致（issue #125 复审）：从固定页选择其他版本时清掉遗留
    // report 参数（刷新落到当前显示版本或普通模块态，不回到遗留固定入口）；
    // 基准同步在清参前完成，这次清参不额外计意图。
    const urlReport = searchParams.get('report');
    if (urlReport && urlReport !== id) {
      lastRequested.current = null;
      setSearchParams({}, { replace: true });
    }
    const seq = beginChoice();
    // 新有效选择开始：错误提示的所有权移交给本次选择（旧 404/失败提示清掉，
    // 迟到请求经意图守卫不得影响新正文与新提示）
    onError(null);
    try {
      const res = await apiClient.get<{ data: { markdown: string } }>(
        `/api/v1/${apiPath}/reports/${id}`,
      );
      if (!intentValid(seq)) return;
      onLoaded(id, res.data.data.markdown, res.data.data as Record<string, unknown>);
    } catch (e: unknown) {
      if (!intentValid(seq)) return;
      if (isAxiosError(e) && e.response?.status === 404) {
        // 深研关联的版本已删除或不可读：清掉过时正文（含旧固定版本的
        // Markdown/下载入口），回到模块默认视图，保留历史入口；提示与
        // 实际视图一致（issue #125 定点复审）。
        onError(`该版本已删除或不可用，已回到${moduleLabel}模块；可从历史列表选择其他版本或重新生成。`);
        onMissing();
        lastRequested.current = null;
        setSearchParams({}, { replace: true });
      } else {
        // 服务/网络故障：保留 URL 供重试，同样清掉正文回到默认视图；文案
        // 复用页面既有 API 错误解析（如板块服务端 500 的具体存档原因）
        onError(formatLoadError
          ? formatLoadError(e)
          : e instanceof Error ? `报告读取失败：${e.message}；可从历史列表重新选择。` : '报告读取失败，可从历史列表重新选择。');
        onMissing();
      }
    }
  }, [apiPath, beginChoice, intentValid, moduleLabel, onLoaded, onMissing, onError, formatLoadError, searchParams, setSearchParams]);

  const clearFixedReport = useCallback(() => {
    if (searchParams.get('report')) {
      lastRequested.current = null;
      setSearchParams({}, { replace: true });
    }
  }, [searchParams, setSearchParams]);

  const requestedReport = searchParams.get('report');
  useEffect(() => {
    if (requestedReport === lastRequested.current) return;
    const previous = lastRequested.current;
    lastRequested.current = requestedReport;
    // URL 每次变化（含清参/浏览器返回）都是新意图：在途旧请求全部失效
    beginChoice();
    if (requestedReport && pattern.test(requestedReport)) {
      void handleSelect(requestedReport);
    } else if (!requestedReport && previous) {
      // 浏览器 Back/外部清参回裸模块：清掉已渲染的旧固定正文（含其下载
      // 入口）。内部清参（生成成功/历史选择/404）已在更新 URL 前把基准
      // 同步成 null，不会进此分支，刚产生/刚选择的内容不受影响。
      onMissing();
    }
  }, [requestedReport, pattern, beginChoice, handleSelect, onMissing]);

  return { beginChoice, intentValid, clearFixedReport, handleSelect };
}
