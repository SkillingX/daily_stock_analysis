/**
 * SSE 生成流测试夹具：真实 ReadableStream<Uint8Array>，排雷与产业链两条入口的
 * hook / 页面测试共用。事件行格式与后端一致：`data: ` + 不转义 JSON + 空行。
 */

const encoder = new TextEncoder();

type StreamChunk = string | Uint8Array;

function responseOf(body: ReadableStream<Uint8Array>): Response {
  return new Response(body, { status: 200, headers: { 'Content-Type': 'text/event-stream' } });
}

function encode(chunk: StreamChunk): Uint8Array {
  return typeof chunk === 'string' ? encoder.encode(chunk) : chunk;
}

/** 一条 SSE 事件行。 */
export function sseEvent(event: object): string {
  return `data: ${JSON.stringify(event)}\n\n`;
}

/** 所有事件合成一个网络块入队后结束（一块含多行）。 */
export function eventResponse(events: object[]): Response {
  return chunkResponse([events.map(sseEvent).join('')]);
}

/** 每个网络块依次入队后结束；字符串按 UTF-8 编码。 */
export function chunkResponse(chunks: StreamChunk[]): Response {
  return responseOf(
    new ReadableStream<Uint8Array>({
      start(controller) {
        for (const chunk of chunks) controller.enqueue(encode(chunk));
        controller.close();
      },
    }),
  );
}

/** 按固定字节数切块：块边界可落在中文字符与一行 JSON 中间。 */
export function byteChunks(text: string, size: number): Uint8Array[] {
  const bytes = encoder.encode(text);
  return Array.from({ length: Math.ceil(bytes.length / size) }, (_, i) =>
    bytes.slice(i * size, (i + 1) * size),
  );
}

/**
 * 让流响应真实 AbortSignal：中止时读取抛出 AbortError，与浏览器中止 fetch 响应体一致。
 */
function abortableWith(
  signal: AbortSignal,
  controller: ReadableStreamDefaultController<Uint8Array>,
): void {
  signal.addEventListener('abort', () => controller.error(signal.reason), { once: true });
}

/** 挂起的流：不推送任何字节，直到被中止。 */
export function stalledResponse(signal: AbortSignal): Response {
  return responseOf(
    new ReadableStream<Uint8Array>({ start: (controller) => abortableWith(signal, controller) }),
  );
}

/**
 * 按时间表推送网络块（毫秒，配合假定时器；同一时刻依次入队），最后一批入队后结束。
 * 中止后不再推送（流已出错）。
 */
export function timedResponse(
  signal: AbortSignal,
  schedule: Array<[atMs: number, ...chunks: StreamChunk[]]>,
): Response {
  return responseOf(
    new ReadableStream<Uint8Array>({
      start(controller) {
        abortableWith(signal, controller);
        for (const [at, ...chunks] of schedule) {
          setTimeout(() => {
            if (signal.aborted) return;
            for (const chunk of chunks) controller.enqueue(encode(chunk));
          }, at);
        }
        setTimeout(() => {
          if (!signal.aborted) controller.close();
        }, schedule.at(-1)?.[0] ?? 0);
      },
    }),
  );
}

/**
 * 两条生成入口共用的样本：中文进度、非 data 行、心跳、畸形 JSON，随后是 done 终态。
 * 非 data 行与畸形行被忽略，心跳不进进度，所以只有 3 条进度步骤。
 */
export const SAMPLE_PROGRESS_SSE = [
  sseEvent({ type: 'thinking', step: 1, message: '调研中：光模块产业链' }),
  'event: ping\n\n',
  ': keep-alive\n\n',
  sseEvent({ type: 'heartbeat' }),
  'data: {not json\n\n',
  sseEvent({ type: 'tool_start', agent: 'alpha', tool: 'score_bottleneck', display_name: '瓶颈打分' }),
  sseEvent({ type: 'generating', message: '撰写报告正文' }),
].join('');
export const SAMPLE_DONE_SSE = sseEvent({
  type: 'done',
  success: true,
  report_id: 'sample_202606271530',
  status: 'success',
  markdown: '# 报告正文',
  total_steps: 24,
  total_tokens: 1234,
  provider: 'minimax',
});
export const SAMPLE_SSE = SAMPLE_PROGRESS_SSE + SAMPLE_DONE_SSE;
