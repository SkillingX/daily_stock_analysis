import { useCallback, useEffect, useRef, useState } from 'react';
import {
  policyMinesweeperApi,
  type PolicyMinesweeperHorizon,
  type PolicyMinesweeperReportDetail,
} from '../api/policyMinesweeper';
import { readSseDataEvents } from './readSseDataEvents';

export type PolicyMinesweeperStatus = 'idle' | 'generating' | 'done' | 'error';

export interface PolicyMinesweeperProgressStep {
  type: string;
  step?: number;
  message?: string;
  tool?: string;
  display_name?: string;
  /** α/β/Ω 角色标记（由后端 progress 事件携带，前端可分阶段高亮）。 */
  agent?: string;
  success?: boolean;
}

/** 生成流事件：进度步骤，或携带报告载荷的 done/error 终态。 */
type PolicyMinesweeperEvent = PolicyMinesweeperProgressStep & {
  report_id?: string;
  markdown?: string;
  status?: string;
  error?: string;
};

/**
 * 政策与公告双维度排雷生成 hook（表单流：一次性 SSE 生成）。
 *
 * - 事件读取：fetch + ReadableStream，`data: ` 行解码与 useSupplyChainReport 共用 readSseDataEvents。
 * - AbortController：用户可取消（cancel）。
 * - 心跳 watchdog：90s 内无任何数据行（含 heartbeat）视为断线 → error。
 * - 状态机：idle → generating → done | error。
 *
 * 差异：generate 多一个 horizon 参数（short/medium/long）。
 * done 事件携带 {report_id, status, markdown, error}；综合分/等级/置信度由
 * 报告正文 Markdown 的 scorecard banner 呈现（详情接口额外提供结构化字段）。
 */
export function usePolicyMinesweeper() {
  const [status, setStatus] = useState<PolicyMinesweeperStatus>('idle');
  const [progressSteps, setProgressSteps] = useState<PolicyMinesweeperProgressStep[]>([]);
  const [report, setReport] = useState<PolicyMinesweeperReportDetail | null>(null);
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
    async (stockCode: string, stockName?: string, horizon: PolicyMinesweeperHorizon = 'medium') => {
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
        const response = await policyMinesweeperApi.generateStream(
          { stock_code: stockCode, stock_name: stockName, horizon },
          { signal: ac.signal },
        );
        // 每个 data 行（含无法解析的行）到达都会续时；终态后跳出，同块剩余事件不再处理
        const events = readSseDataEvents<PolicyMinesweeperEvent>(response.body, resetWatchdog);
        let doneReceived = false;
        for await (const event of events) {
          if (event.type === 'done') {
            doneReceived = true;
            const rid = event.report_id ?? null;
            setReportId(rid);
            setReport({
              id: rid ?? '',
              stock_code: stockCode,
              stock_name: stockName || stockCode,
              markdown: event.markdown || '',
              status: event.status,
              horizon,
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
