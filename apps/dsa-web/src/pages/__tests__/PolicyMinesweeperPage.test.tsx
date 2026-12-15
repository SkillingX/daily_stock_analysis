import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { act, render, screen, fireEvent, waitFor } from '@testing-library/react';
import { PolicyMinesweeperPage } from '../PolicyMinesweeperPage';
import {
  SAMPLE_DONE_SSE,
  SAMPLE_PROGRESS_SSE,
  byteChunks,
  eventResponse,
  stalledResponse,
  timedResponse,
} from '../../test/sseStream';

const { getReports, generateStream } = vi.hoisted(() => ({
  getReports: vi.fn(),
  generateStream: vi.fn(),
}));

vi.mock('../../api/policyMinesweeper', () => ({
  policyMinesweeperApi: { getReports, generateStream },
}));

// 隔离重型子组件：本测试只验证页面装配/交互，不验证联想/Markdown 渲染内部
vi.mock('../../components/StockAutocomplete/StockAutocomplete', () => ({
  // 回车等价于选中联想项：把股票交给页面的 onSubmit
  StockAutocomplete: (props: {
    placeholder?: string;
    disabled?: boolean;
    onSubmit: (code: string, name?: string) => void;
  }) => (
    <input
      data-testid="stock-input"
      placeholder={props.placeholder}
      disabled={props.disabled}
      onKeyDown={(e) => {
        if (e.key === 'Enter') props.onSubmit('600519', '贵州茅台');
      }}
    />
  ),
}));
vi.mock('../../components/report/ReportMarkdownBody', () => ({
  ReportMarkdownBody: ({ content }: { content: string }) => <div>{content}</div>,
}));

const TIMEOUT_ERROR = '连接超时中断。若报告已生成，可在左侧历史列表查看。';

/** 经页面入口发起生成：回车选中股票 → 点击开始排雷 */
function startGeneration() {
  fireEvent.keyDown(screen.getByTestId('stock-input'), { key: 'Enter' });
  fireEvent.click(screen.getByRole('button', { name: /开始排雷/ }));
}

describe('PolicyMinesweeperPage', () => {
  beforeEach(() => {
    getReports.mockReset();
    getReports.mockResolvedValue([]);
    generateStream.mockReset();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it('渲染标题 + 空状态提示 + 开始排雷按钮，并加载历史', async () => {
    render(<PolicyMinesweeperPage />);

    expect(screen.getByText('政策与公告双维度排雷')).toBeInTheDocument();
    expect(screen.getByText(/三角色并行/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /开始排雷/ })).toBeInTheDocument();

    await waitFor(() => expect(getReports).toHaveBeenCalledWith(50));
  });

  it('未选股票点开始排雷 → 提示请先选择', async () => {
    render(<PolicyMinesweeperPage />);

    fireEvent.click(screen.getByRole('button', { name: /开始排雷/ }));

    expect(await screen.findByText('请先选择一只 A 股')).toBeInTheDocument();
  });

  it('时间窗口默认中期，点击长期后高亮切换', async () => {
    render(<PolicyMinesweeperPage />);

    const longBtn = screen.getByRole('button', { name: '长期' });
    const mediumBtn = screen.getByRole('button', { name: '中期' });
    // 默认中期高亮、长期不高亮
    expect(mediumBtn.className).toContain('bg-cyan');
    expect(longBtn.className).not.toContain('bg-cyan');

    fireEvent.click(longBtn);

    // 切换后长期高亮、中期取消
    expect(longBtn.className).toContain('bg-cyan');
    expect(mediumBtn.className).not.toContain('bg-cyan');
  });

  it('分块字节流：生成中显示中文进度，完成后展示报告并刷新历史', async () => {
    vi.useFakeTimers();
    // 进度每 5 字节一块（切在中文与 JSON 中间）先到，终态分块稍后到
    generateStream.mockImplementationOnce((_payload, { signal }) =>
      timedResponse(signal, [
        [0, ...byteChunks(SAMPLE_PROGRESS_SSE, 5)],
        [1000, ...byteChunks(SAMPLE_DONE_SSE, 5)],
      ]),
    );
    render(<PolicyMinesweeperPage />);
    startGeneration();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });

    // 心跳、非 data 行与畸形 JSON 不入进度列表
    expect(screen.getByText('分析步骤（3）')).toBeInTheDocument();
    expect(screen.getByText('调研中：光模块产业链')).toBeInTheDocument();
    expect(screen.getByText('调用工具：瓶颈打分')).toBeInTheDocument();
    expect(screen.getByText('撰写报告正文')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /复制 Markdown/ })).not.toBeInTheDocument();

    await act(async () => {
      await vi.advanceTimersByTimeAsync(1000);
    });

    expect(screen.getByText('# 报告正文')).toBeInTheDocument();
    expect(getReports).toHaveBeenCalledTimes(2);
  });

  it('生成失败（done 无报告 ID）→ 展示错误文案', async () => {
    generateStream.mockResolvedValueOnce(
      eventResponse([
        { type: 'heartbeat' },
        { type: 'done', status: 'failed', message: '综合裁决失败' },
      ]),
    );
    render(<PolicyMinesweeperPage />);
    startGeneration();

    expect(await screen.findByText('综合裁决失败')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /复制 Markdown/ })).not.toBeInTheDocument();
  });

  it('90s 无数据行超时 → 展示超时文案，不回到空状态', async () => {
    vi.useFakeTimers();
    generateStream.mockImplementationOnce((_payload, { signal }) => stalledResponse(signal));
    render(<PolicyMinesweeperPage />);
    startGeneration();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(90_000);
    });

    expect(screen.getByText(TIMEOUT_ERROR)).toBeInTheDocument();
    expect(screen.queryByText(/输入 A 股代码或名称/)).not.toBeInTheDocument();
  });
});
