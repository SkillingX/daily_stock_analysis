/**
 * 读取浏览器端一次性生成流的 SSE 事件（仅 usePolicyMinesweeper / useSupplyChainReport 使用）：
 * 按网络块读取响应体，缓冲未以换行结束的行，逐个产出 `data: {json}` 事件。
 *
 * - 非 `data: ` 行与无法解析的行被忽略。
 * - 每收到一行 data（含无法解析的行）先调用 onDataLine，心跳续时依赖它。
 * - 未以换行结束的尾行不产出，由调用方按提前 EOF 处理。
 */
export async function* readSseDataEvents<T>(
  body: ReadableStream<Uint8Array> | null,
  onDataLine: () => void,
): AsyncGenerator<T> {
  const reader = body?.getReader();
  if (!reader) {
    throw new Error('SSE 流不可用');
  }
  const decoder = new TextDecoder();
  let buffer = '';
  while (true) {
    const { done, value } = await reader.read();
    if (done) return;
    buffer += decoder.decode(value, { stream: true });
    const lines = buffer.split('\n');
    buffer = lines.pop() ?? '';
    for (const line of lines) {
      if (!line.startsWith('data: ')) continue;
      onDataLine();
      let event: T;
      try {
        event = JSON.parse(line.slice(6)) as T;
      } catch {
        continue;
      }
      yield event;
    }
  }
}
