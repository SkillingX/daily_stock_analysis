import { act, cleanup, renderHook, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const generateStream = vi.hoisted(() => vi.fn());
vi.mock('../../api/supplyChainReports', () => ({
  supplyChainReportApi: { generateStream },
}));

import { useSupplyChainReport } from '../useSupplyChainReport';
import {
  SAMPLE_SSE,
  byteChunks,
  chunkResponse,
  eventResponse,
  sseEvent,
  stalledResponse,
  timedResponse,
} from '../../test/sseStream';

const TIMEOUT_ERROR = '连接超时中断。若报告已生成，可在左侧历史列表查看。';

describe('useSupplyChainReport', () => {
  beforeEach(() => {
    generateStream.mockReset();
  });

  afterEach(() => {
    cleanup();
    vi.useRealTimers();
  });

  it('done 事件（带 report_id）→ status done，report 含 topic/markdown', async () => {
    generateStream.mockResolvedValueOnce(
      eventResponse([
        { type: 'thinking', step: 1, message: '调研中' },
        { type: 'tool_done', tool: 'score_supply_chain_bottleneck', display_name: '瓶颈打分', success: true },
        { type: 'done', success: true, report_id: 'sc_202606271530_1', status: 'success', markdown: '# 报告', total_steps: 24 },
      ]),
    );

    const { result } = renderHook(() => useSupplyChainReport());
    await act(async () => {
      await result.current.generate('光模块产业链', 'CPO 上游');
    });

    expect(result.current.status).toBe('done');
    expect(result.current.reportId).toBe('sc_202606271530_1');
    expect(result.current.report?.markdown).toBe('# 报告');
    expect(result.current.report?.topic).toBe('光模块产业链');
    expect(result.current.report?.research_hint).toBe('CPO 上游');
    expect(result.current.report?.status).toBe('success');
    expect(result.current.progressSteps).toHaveLength(2);
  });

  it('done 事件无 report_id → status error', async () => {
    generateStream.mockResolvedValueOnce(
      eventResponse([{ type: 'done', success: false, report_id: null, message: '生成失败' }]),
    );

    const { result } = renderHook(() => useSupplyChainReport());
    await act(async () => {
      await result.current.generate('主题');
    });

    expect(result.current.status).toBe('error');
    expect(result.current.error).toBe('生成失败');
  });

  it('error 事件 → status error', async () => {
    generateStream.mockResolvedValueOnce(eventResponse([{ type: 'error', message: '后端炸了' }]));

    const { result } = renderHook(() => useSupplyChainReport());
    await act(async () => {
      await result.current.generate('主题');
    });

    expect(result.current.status).toBe('error');
    expect(result.current.error).toBe('后端炸了');
  });

  it('heartbeat 不进入进度步骤（仅重置 watchdog）', async () => {
    generateStream.mockResolvedValueOnce(
      eventResponse([
        { type: 'heartbeat' },
        { type: 'heartbeat' },
        { type: 'done', success: true, report_id: 'sc_x', markdown: '# x' },
      ]),
    );

    const { result } = renderHook(() => useSupplyChainReport());
    await act(async () => {
      await result.current.generate('主题');
    });

    expect(result.current.progressSteps).toHaveLength(0);
    expect(result.current.status).toBe('done');
  });

  it('thinking/tool_start/generating 进入进度步骤', async () => {
    generateStream.mockResolvedValueOnce(
      eventResponse([
        { type: 'thinking', message: '分析' },
        { type: 'tool_start', tool: 't', display_name: '工具' },
        { type: 'generating', message: '生成中' },
        { type: 'done', success: true, report_id: 'sc_x', markdown: '# x' },
      ]),
    );

    const { result } = renderHook(() => useSupplyChainReport());
    await act(async () => {
      await result.current.generate('主题');
    });

    expect(result.current.progressSteps.map((s) => s.type)).toEqual([
      'thinking',
      'tool_start',
      'generating',
    ]);
  });

  it('分块字节流：中文与单行 JSON 跨网络块，进度与报告完整', async () => {
    // 每 5 字节一块：与 3 字节的中文不整除，必切在字符中间
    generateStream.mockResolvedValueOnce(chunkResponse(byteChunks(SAMPLE_SSE, 5)));

    const { result } = renderHook(() => useSupplyChainReport());
    await act(async () => {
      await result.current.generate('光模块产业链', 'CPO 上游');
    });

    expect(result.current.status).toBe('done');
    expect(result.current.error).toBeNull();
    expect(result.current.reportId).toBe('sample_202606271530');
    expect(result.current.report).toMatchObject({
      markdown: '# 报告正文',
      status: 'success',
      topic: '光模块产业链',
      research_hint: 'CPO 上游',
      total_steps: 24,
      total_tokens: 1234,
      provider: 'minimax',
    });
    // 心跳、非 data 行与畸形 JSON 不入进度
    expect(result.current.progressSteps).toMatchObject([
      { type: 'thinking', message: '调研中：光模块产业链' },
      { type: 'tool_start', display_name: '瓶颈打分' },
      { type: 'generating', message: '撰写报告正文' },
    ]);
  });

  it('每个数据行（含无法解析的行）都续时，心跳与畸形行不进进度', async () => {
    vi.useFakeTimers();
    // 相邻数据行间隔 60s：任一行不续时，90s watchdog 都会超时
    generateStream.mockImplementationOnce((_payload, { signal }) =>
      timedResponse(signal, [
        [0, sseEvent({ type: 'thinking', message: '开始调研' })],
        [60_000, 'data: {not json\n\n'],
        [120_000, sseEvent({ type: 'heartbeat' })],
        [180_000, sseEvent({ type: 'done', report_id: 'sc_x', markdown: '# x' })],
      ]),
    );

    const { result } = renderHook(() => useSupplyChainReport());
    await act(async () => {
      result.current.generate('主题');
      await vi.advanceTimersByTimeAsync(180_000);
    });

    expect(result.current.status).toBe('done');
    expect(result.current.progressSteps.map((s) => s.message)).toEqual(['开始调研']);
  });

  it('未以换行结束的尾行不作为事件：按提前 EOF 处理', async () => {
    generateStream.mockResolvedValueOnce(
      chunkResponse(['data: {"type":"done","report_id":"sc_x","markdown":"# x"}']),
    );

    const { result } = renderHook(() => useSupplyChainReport());
    await act(async () => {
      await result.current.generate('主题');
    });

    expect(result.current.status).toBe('error');
    expect(result.current.error).toContain('历史列表');
    expect(result.current.report).toBeNull();
  });

  it('终态后同块剩余事件不再改变结果', async () => {
    generateStream.mockResolvedValueOnce(
      chunkResponse([
        sseEvent({ type: 'done', report_id: 'sc_x', status: 'success', markdown: '# x' }) +
          sseEvent({ type: 'thinking', message: '迟到的进度' }) +
          sseEvent({ type: 'error', message: '迟到的错误' }),
      ]),
    );

    const { result } = renderHook(() => useSupplyChainReport());
    await act(async () => {
      await result.current.generate('主题');
    });

    expect(result.current.status).toBe('done');
    expect(result.current.reportId).toBe('sc_x');
    expect(result.current.error).toBeNull();
    expect(result.current.progressSteps).toHaveLength(0);
  });

  it('SSE 提前关闭无 done/error → status error（提示去历史列表）', async () => {
    generateStream.mockResolvedValueOnce(eventResponse([{ type: 'thinking', message: 'x' }]));

    const { result } = renderHook(() => useSupplyChainReport());
    await act(async () => {
      await result.current.generate('主题');
    });

    expect(result.current.status).toBe('error');
    expect(result.current.error).toContain('历史列表');
  });

  it('90s 无数据行（非 data 行不续时）：中止读取后仍是超时文案与 error 状态', async () => {
    vi.useFakeTimers();
    generateStream.mockImplementationOnce((_payload, { signal }) =>
      timedResponse(signal, [
        [0, sseEvent({ type: 'thinking', message: '开始调研' })],
        [60_000, ': keep-alive\n\n'],
        [100_000, sseEvent({ type: 'done', report_id: 'sc_x', markdown: '# x' })],
      ]),
    );

    const { result } = renderHook(() => useSupplyChainReport());
    await act(async () => {
      result.current.generate('主题');
      await vi.advanceTimersByTimeAsync(90_000);
    });

    expect(result.current.status).toBe('error');
    expect(result.current.error).toBe(TIMEOUT_ERROR);
    expect(result.current.report).toBeNull();
  });

  it('主动取消：中止读取抛出 AbortError → 回到 idle', async () => {
    generateStream.mockImplementationOnce((_payload, { signal }) => stalledResponse(signal));

    const { result } = renderHook(() => useSupplyChainReport());
    await act(async () => {
      result.current.generate('主题');
    });
    expect(result.current.status).toBe('generating');

    await act(async () => {
      result.current.cancel();
    });
    expect(result.current.status).toBe('idle');
    expect(result.current.error).toBeNull();
  });

  it('reset 清空全部状态', async () => {
    generateStream.mockResolvedValueOnce(
      eventResponse([{ type: 'done', success: true, report_id: 'sc_x', markdown: '# x' }]),
    );
    const { result } = renderHook(() => useSupplyChainReport());
    await act(async () => {
      await result.current.generate('主题');
    });
    expect(result.current.report).not.toBeNull();

    act(() => {
      result.current.reset();
    });
    expect(result.current.status).toBe('idle');
    expect(result.current.report).toBeNull();
    expect(result.current.reportId).toBeNull();
    expect(result.current.progressSteps).toHaveLength(0);
  });

  it('卸载时清理不抛错', async () => {
    generateStream.mockImplementationOnce((_payload, { signal }) => stalledResponse(signal));
    const { result, unmount } = renderHook(() => useSupplyChainReport());
    await act(async () => {
      result.current.generate('主题');
    });
    expect(() => unmount()).not.toThrow();
  });

  it('generateStream 传 signal（AbortController）', async () => {
    generateStream.mockResolvedValueOnce(
      eventResponse([{ type: 'done', success: true, report_id: 'sc_x', markdown: '# x' }]),
    );
    const { result } = renderHook(() => useSupplyChainReport());
    await act(async () => {
      await result.current.generate('主题');
    });

    expect(generateStream).toHaveBeenCalledWith(
      expect.any(Object),
      expect.objectContaining({ signal: expect.any(AbortSignal) }),
    );
  });

  it('SSE 流不可用（response 无 body）→ error', async () => {
    generateStream.mockResolvedValueOnce({ ok: true } as Response);
    const { result } = renderHook(() => useSupplyChainReport());
    await act(async () => {
      await result.current.generate('主题');
    });
    expect(result.current.status).toBe('error');
    expect(result.current.error).toBe('SSE 流不可用');
  });

  it('generateStream 非 abort 网络错误 → error 带 message', async () => {
    generateStream.mockRejectedValueOnce(new Error('网络断了'));
    const { result } = renderHook(() => useSupplyChainReport());
    await act(async () => {
      await result.current.generate('主题');
    });
    expect(result.current.status).toBe('error');
    expect(result.current.error).toBe('网络断了');
  });

  it('等待 generating 状态切到 done（waitFor 行为验证）', async () => {
    generateStream.mockResolvedValueOnce(
      eventResponse([{ type: 'done', success: true, report_id: 'sc_x', markdown: '# x' }]),
    );
    const { result } = renderHook(() => useSupplyChainReport());

    await act(async () => {
      result.current.generate('主题');
    });

    await waitFor(() => expect(result.current.status).toBe('done'));
  });
});
