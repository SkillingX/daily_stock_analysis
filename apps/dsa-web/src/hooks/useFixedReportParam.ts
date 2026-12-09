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
  /** 失败文案落点（各页既有 setError）。 */
  onError: (message: string) => void;
}

/**
 * 深研报告关联的固定版本入口（issue #124/#125，三个专项模块共用同一行为）：
 * URL ?report={id} 变化时直达该版本；未登录由全局守卫回跳，登录后仍回到本页
 * 同一版本。404（版本已删除或不可读）提示并回到模块默认视图；其他读取失败
 * 清掉正文回到默认视图，URL 保留供重试。
 */
export function useFixedReportParam(options: FixedReportHandlers): {
  beginChoice: () => number;
  /** 当前最新选择意图序号：完成结果只有匹配最新意图才可写入页面内容。 */
  currentChoice: () => number;
  handleSelect: (id: string) => Promise<void>;
  searchParams: URLSearchParams;
  setSearchParams: (next: Record<string, string>, opts?: { replace?: boolean }) => void;
} {
  const { pattern, apiPath, moduleLabel, onLoaded, onMissing, onError } = options;
  const [searchParams, setSearchParams] = useSearchParams();
  // URL 请求驱动的固定版本打开：只按 URL 变化加载（选择历史/独立生成不回跳旧版）。
  const lastRequested = useRef<string | null>(null);
  // 选择意图序号（issue #124）：URL 请求、历史选择、生成都算一次选择意图，
  // 开始时递增；只有最新意图的完成结果可写入当前内容——慢的旧 GET/404 不能
  // 盖掉已显示的新结果，慢的生成完成不能覆盖 URL 已指向的其他版本。
  const choiceSeq = useRef(0);
  const beginChoice = useCallback(() => ++choiceSeq.current, []);
  const currentChoice = useCallback(() => choiceSeq.current, []);

  const handleSelect = useCallback(async (id: string) => {
    const seq = beginChoice();
    try {
      const res = await apiClient.get<{ data: { markdown: string } }>(
        `/api/v1/${apiPath}/reports/${id}`,
      );
      if (seq !== choiceSeq.current) return;
      onLoaded(id, res.data.data.markdown, res.data.data as Record<string, unknown>);
    } catch (e: unknown) {
      if (seq !== choiceSeq.current) return;
      if (isAxiosError(e) && e.response?.status === 404) {
        // 深研关联的版本已删除或不可读：回到模块默认视图，保留历史入口
        onError(`该版本已删除或不可用，已回到${moduleLabel}模块；可从历史列表选择其他版本或重新生成。`);
      } else {
        onError(e instanceof Error ? `报告读取失败：${e.message}；可从历史列表重新选择。` : '报告读取失败，可从历史列表重新选择。');
      }
      onMissing();
      if (isAxiosError(e) && e.response?.status === 404) setSearchParams({}, { replace: true });
    }
  }, [apiPath, beginChoice, moduleLabel, onLoaded, onMissing, onError, setSearchParams]);

  const requestedReport = searchParams.get('report');
  useEffect(() => {
    if (requestedReport === lastRequested.current) return;
    lastRequested.current = requestedReport;
    if (requestedReport && pattern.test(requestedReport)) {
      void handleSelect(requestedReport);
    }
  }, [requestedReport, pattern, handleSelect]);

  return { beginChoice, currentChoice, handleSelect, searchParams, setSearchParams };
}
