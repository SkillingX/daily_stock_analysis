import { describe, expect, it, vi, beforeEach, afterEach } from 'vitest';
import { act, cleanup, renderHook } from '@testing-library/react';
import { usePolicyMinesweeper } from '../usePolicyMinesweeper';
import {
  SAMPLE_SSE,
  byteChunks,
  chunkResponse,
  eventResponse,
  sseEvent,
  stalledResponse,
  timedResponse,
} from '../../test/sseStream';

const { generateStream } = vi.hoisted(() => ({
  generateStream: vi.fn(),
}));

vi.mock('../../api/policyMinesweeper', () => ({
  policyMinesweeperApi: { generateStream },
}));

const TIMEOUT_ERROR = '连接超时中断。若报告已生成，可在左侧历史列表查看。';

describe('usePolicyMinesweeper', () => {
  beforeEach(() => {
    generateStream.mockReset();
  });

  afterEach(() => {
    cleanup();
    vi.useRealTimers();
  });

  it('done 事件驱动 idle → generating → done，并填充 report/reportId', async () => {
    generateStream.mockResolvedValueOnce(
      chunkResponse([
        'data: {"type":"thinking","message":"开始排雷..."}\n\n',
        'data: {"type":"tool_start","agent":"alpha","tool":"search_stock_news","display_name":"搜索新闻"}\n\n',
        'data: {"type":"done","report_id":"600519_202606261200","status":"success","markdown":"# 排雷报告"}\n\n',
      ]),
    );

    const { result } = renderHook(() => usePolicyMinesweeper());
    expect(result.current.status).toBe('idle');

    await act(async () => {
      await result.current.generate('600519', '贵州茅台', 'medium');
    });

    expect(result.current.status).toBe('done');
    expect(result.current.reportId).toBe('600519_202606261200');
    expect(result.current.report?.markdown).toBe('# 排雷报告');
    expect(result.current.report?.horizon).toBe('medium');
    // thinking + tool_start 入进度步骤；done 不入
    expect(result.current.progressSteps).toHaveLength(2);
    expect(result.current.error).toBeNull();
    // horizon 透传到 api 调用
    expect(generateStream).toHaveBeenCalledWith(
      { stock_code: '600519', stock_name: '贵州茅台', horizon: 'medium' },
      { signal: expect.any(AbortSignal) },
    );
  });

  it('分块字节流：中文与单行 JSON 跨网络块，进度与报告完整', async () => {
    // 每 5 字节一块：与 3 字节的中文不整除，必切在字符中间
    generateStream.mockResolvedValueOnce(chunkResponse(byteChunks(SAMPLE_SSE, 5)));

    const { result } = renderHook(() => usePolicyMinesweeper());
    await act(async () => {
      await result.current.generate('600519', '贵州茅台', 'short');
    });

    expect(result.current.status).toBe('done');
    expect(result.current.error).toBeNull();
    expect(result.current.reportId).toBe('sample_202606271530');
    expect(result.current.report).toMatchObject({
      markdown: '# 报告正文',
      status: 'success',
      stock_code: '600519',
      stock_name: '贵州茅台',
      horizon: 'short',
    });
    // 心跳、非 data 行与畸形 JSON 不入进度
    expect(result.current.progressSteps).toMatchObject([
      { type: 'thinking', message: '调研中：光模块产业链' },
      { type: 'tool_start', agent: 'alpha', display_name: '瓶颈打分' },
      { type: 'generating', message: '撰写报告正文' },
    ]);
  });

  it('每个数据行（含无法解析的行）都续时，心跳与畸形行不进进度', async () => {
    vi.useFakeTimers();
    // 相邻数据行间隔 60s：任一行不续时，90s watchdog 都会超时
    generateStream.mockImplementationOnce((_payload, { signal }) =>
      timedResponse(signal, [
        [0, sseEvent({ type: 'thinking', message: '开始排雷' })],
        [60_000, 'data: {not json\n\n'],
        [120_000, sseEvent({ type: 'heartbeat' })],
        [180_000, sseEvent({ type: 'done', report_id: '600519_x', markdown: '# x' })],
      ]),
    );

    const { result } = renderHook(() => usePolicyMinesweeper());
    await act(async () => {
      result.current.generate('600519');
      await vi.advanceTimersByTimeAsync(180_000);
    });

    expect(result.current.status).toBe('done');
    expect(result.current.progressSteps.map((s) => s.message)).toEqual(['开始排雷']);
  });

  it('未以换行结束的尾行不作为事件：按提前 EOF 处理', async () => {
    generateStream.mockResolvedValueOnce(
      chunkResponse(['data: {"type":"done","report_id":"600519_x","markdown":"# x"}']),
    );

    const { result } = renderHook(() => usePolicyMinesweeper());
    await act(async () => {
      await result.current.generate('600519');
    });

    expect(result.current.status).toBe('error');
    expect(result.current.error).toContain('未收到完整报告');
    expect(result.current.report).toBeNull();
  });

  it('终态后同块剩余事件不再改变结果', async () => {
    generateStream.mockResolvedValueOnce(
      chunkResponse([
        sseEvent({ type: 'done', report_id: '600519_x', status: 'success', markdown: '# x' }) +
          sseEvent({ type: 'thinking', message: '迟到的进度' }) +
          sseEvent({ type: 'error', message: '迟到的错误' }),
      ]),
    );

    const { result } = renderHook(() => usePolicyMinesweeper());
    await act(async () => {
      await result.current.generate('600519');
    });

    expect(result.current.status).toBe('done');
    expect(result.current.reportId).toBe('600519_x');
    expect(result.current.error).toBeNull();
    expect(result.current.progressSteps).toHaveLength(0);
  });

  it('error 事件驱动 → error 状态并带消息', async () => {
    generateStream.mockResolvedValueOnce(
      chunkResponse(['data: {"type":"error","message":"综合裁决失败"}\n\n']),
    );

    const { result } = renderHook(() => usePolicyMinesweeper());

    await act(async () => {
      await result.current.generate('300750', '示例公司');
    });

    expect(result.current.status).toBe('error');
    expect(result.current.error).toBe('综合裁决失败');
    expect(result.current.report).toBeNull();
  });

  it('done 事件无 report_id → error 状态（一块含多行，心跳不入进度）', async () => {
    generateStream.mockResolvedValueOnce(
      eventResponse([
        { type: 'thinking', message: '分析中' },
        { type: 'heartbeat' },
        { type: 'done', status: 'failed', message: '综合裁决失败' },
      ]),
    );

    const { result } = renderHook(() => usePolicyMinesweeper());

    await act(async () => {
      await result.current.generate('300750', '示例公司');
    });

    expect(result.current.status).toBe('error');
    expect(result.current.error).toBe('综合裁决失败');
    expect(result.current.reportId).toBeNull();
    expect(result.current.progressSteps).toHaveLength(1);
  });

  it('reset 清空所有状态回 idle', async () => {
    generateStream.mockResolvedValueOnce(
      chunkResponse(['data: {"type":"done","report_id":"600519_x","status":"success","markdown":"# x"}\n\n']),
    );

    const { result } = renderHook(() => usePolicyMinesweeper());
    await act(async () => {
      await result.current.generate('600519');
    });
    expect(result.current.status).toBe('done');

    act(() => {
      result.current.reset();
    });

    expect(result.current.status).toBe('idle');
    expect(result.current.report).toBeNull();
    expect(result.current.reportId).toBeNull();
    expect(result.current.progressSteps).toEqual([]);
    expect(result.current.error).toBeNull();
  });

  it('流提前结束且无 done/error → error（连接不完整）', async () => {
    generateStream.mockResolvedValueOnce(chunkResponse(['data: {"type":"thinking","message":"思考中..."}\n\n']));

    const { result } = renderHook(() => usePolicyMinesweeper());

    await act(async () => {
      await result.current.generate('600519');
    });

    expect(result.current.status).toBe('error');
    expect(result.current.error).toContain('未收到完整报告');
  });

  it('90s 无数据行（非 data 行不续时）：中止读取后仍是超时文案与 error 状态', async () => {
    vi.useFakeTimers();
    generateStream.mockImplementationOnce((_payload, { signal }) =>
      timedResponse(signal, [
        [0, sseEvent({ type: 'thinking', message: '开始排雷' })],
        [60_000, ': keep-alive\n\n'],
        [100_000, sseEvent({ type: 'done', report_id: '600519_x', markdown: '# x' })],
      ]),
    );

    const { result } = renderHook(() => usePolicyMinesweeper());
    await act(async () => {
      result.current.generate('600519');
      await vi.advanceTimersByTimeAsync(90_000);
    });

    expect(result.current.status).toBe('error');
    expect(result.current.error).toBe(TIMEOUT_ERROR);
    expect(result.current.report).toBeNull();
  });

  it('主动取消：中止读取抛出 AbortError → 回到 idle', async () => {
    generateStream.mockImplementationOnce((_payload, { signal }) => stalledResponse(signal));

    const { result } = renderHook(() => usePolicyMinesweeper());
    await act(async () => {
      result.current.generate('600519');
    });
    expect(result.current.status).toBe('generating');

    await act(async () => {
      result.current.cancel();
    });
    expect(result.current.status).toBe('idle');
    expect(result.current.error).toBeNull();
  });

  it('SSE 流不可用（response 无 body）→ error', async () => {
    generateStream.mockResolvedValueOnce({ ok: true } as Response);
    const { result } = renderHook(() => usePolicyMinesweeper());
    await act(async () => {
      await result.current.generate('600519');
    });
    expect(result.current.status).toBe('error');
    expect(result.current.error).toBe('SSE 流不可用');
  });
});
