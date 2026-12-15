import { useCallback, useEffect, useRef, useState } from 'react';
import {
  supplyChainReportApi,
  type SupplyChainReportDetail,
} from '../api/supplyChainReports';
import { readSseDataEvents } from './readSseDataEvents';

export type SupplyChainReportStatus = 'idle' | 'generating' | 'done' | 'error';

export interface SupplyChainProgressStep {
  type: string;
  step?: number;
  message?: string;
  tool?: string;
  display_name?: string;
  success?: boolean;
}

/** 生成流事件：进度步骤，或携带报告载荷的 done/error 终态。 */
type SupplyChainEvent = SupplyChainProgressStep & {
  report_id?: string;
  markdown?: string;
  status?: string;
  error?: string;
  total_steps?: number;
  total_tokens?: number;
  provider?: string;
};

/**
 * 供应链分析表单式报告生成 hook（一次性 SSE 生成）。
 *
 * - 事件读取：fetch + ReadableStream，`data: ` 行解码与 usePolicyMinesweeper 共用 readSseDataEvents。
 * - AbortController：用户可取消（cancel）。
 * - 心跳 watchdog：90s 内无任何数据行（含 heartbeat）视为断线 → error。
 * - 状态机：idle → generating → done | error。
 *
 * 注意：断线不做自动重连（一次性生成，重连=重复生成浪费）。断线提示用户
 * 去"历史列表"查看（报告可能已在后端生成落盘）。
 */
export function useSupplyChainReport() {
  const [status, setStatus] = useState<SupplyChainReportStatus>('idle');
  const [progressSteps, setProgressSteps] = useState<SupplyChainProgressStep[]>([]);
  const [report, setReport] = useState<SupplyChainReportDetail | null>(null);
  const [reportId, setReportId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const abortRef = useRef<AbortController | null>(null);
  const watchdogRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  // 90s 无数据行 = 断线（服务端每 30s 发心跳，90s 容忍 2 次心跳丢失）
  const WATCHDOG_MS = 90_000;

  const clearWatchdog = useCallback(() => {
    if (watchdogRef.current) {
      clearTimeout(watchdogRef.current);
      watchdogRef.current = null;
    }
  }, []);

  const generate = useCallback(
    async (
      topic: string,
      researchHint?: string,
      stockCode?: string,
      stockName?: string,
    ) => {
      // 重置状态
      setStatus('generating');
      setProgressSteps([]);
      setReport(null);
      setReportId(null);
      setError(null);

      const ac = new AbortController();
      abortRef.current = ac;
      // 本次请求是否被 watchdog 中止：读取同样抛出 AbortError，但终态是超时 error 而非用户取消
      let timedOut = false;
      const resetWatchdog = () => {
        clearWatchdog();
        watchdogRef.current = setTimeout(() => {
          timedOut = true;
          ac.abort();
          setStatus('error');
          setError('连接超时中断。若报告已生成，可在左侧历史列表查看。');
        }, WATCHDOG_MS);
      };
      resetWatchdog();

      try {
        const response = await supplyChainReportApi.generateStream(
          {
            topic,
            research_hint: researchHint,
            stock_code: stockCode,
            stock_name: stockName,
          },
          { signal: ac.signal },
        );
        // 每个 data 行（含无法解析的行）到达都会续时；终态后跳出，同块剩余事件不再处理
        const events = readSseDataEvents<SupplyChainEvent>(response.body, resetWatchdog);
        let doneReceived = false;
        for await (const event of events) {
          if (event.type === 'done') {
            doneReceived = true;
            const rid = event.report_id ?? null;
            setReportId(rid);
            setReport({
              id: rid ?? '',
              topic,
              research_hint: researchHint,
              stock_code: stockCode,
              stock_name: stockName,
              markdown: event.markdown || '',
              status: event.status,
              total_steps: event.total_steps,
              total_tokens: event.total_tokens,
              provider: event.provider,
            });
            if (rid) {
              setStatus('done');
            } else {
              setStatus('error');
              setError(event.message || event.error || '报告生成失败');
            }
            break;
          }

          if (event.type === 'error') {
            doneReceived = true;
            setStatus('error');
            setError(event.message || '生成失败，请重试');
            break;
          }

          if (event.type === 'heartbeat') continue; // 心跳仅用于续时，不入 steps

          // thinking / tool_start / tool_done / generating → 进度步骤
          setProgressSteps((prev) => [...prev, event]);
        }

        // 流正常结束但没收到 done/error 事件
        if (!doneReceived && !ac.signal.aborted) {
          setStatus('error');
          setError('连接已结束但未收到完整报告，请稍后在历史列表查看或重试。');
        }
      } catch (e: unknown) {
        const err = e as { name?: string; message?: string };
        if (err?.name === 'AbortError') {
          // 用户取消：静默回 idle；watchdog 超时保留其 error 文案
          if (!timedOut) setStatus('idle');
        } else {
          setStatus('error');
          setError(err?.message || '连接失败，请检查网络后重试');
        }
      } finally {
        clearWatchdog();
        abortRef.current = null;
      }
    },
    [clearWatchdog],
  );

  const cancel = useCallback(() => {
    if (abortRef.current) {
      abortRef.current.abort();
    }
    setStatus('idle');
  }, []);

  const reset = useCallback(() => {
    if (abortRef.current) {
      abortRef.current.abort();
    }
    clearWatchdog();
    setStatus('idle');
    setProgressSteps([]);
    setReport(null);
    setReportId(null);
    setError(null);
  }, [clearWatchdog]);

  // 卸载时清理
  useEffect(() => {
    return () => {
      if (abortRef.current) {
        abortRef.current.abort();
      }
      clearWatchdog();
    };
  }, [clearWatchdog]);

  return { status, progressSteps, report, reportId, error, generate, cancel, reset };
}
