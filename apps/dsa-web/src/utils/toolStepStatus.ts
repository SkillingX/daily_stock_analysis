/**
 * 工具终态的统一展示语义（issue #174）。
 *
 * 问股与各专项会话页、深研/专项报告页共用同一套动词与状态样式，保证同一
 * tool_done 事件在各页面显示一致。事件来自 SSE 自由形状，status 按已知
 * 终态集合校验；旧事件只有 success 布尔值时按原行为回退。
 */

const KNOWN_STATUSES: ReadonlySet<string> = new Set([
  'success',
  'partial',
  'failed',
  'timeout',
  'cancelled',
]);

export interface ToolStepLike {
  status?: string;
  success?: boolean;
}

export function toolStepVerb(step: ToolStepLike): string {
  const status = step.status;
  if (status && KNOWN_STATUSES.has(status)) {
    switch (status) {
      case 'partial':
        return '部分成功';
      case 'failed':
        return '失败';
      case 'timeout':
        return '超时';
      case 'cancelled':
        return '已取消';
      default:
        return '完成';
    }
  }
  return step.success === false ? '失败' : '完成';
}

export interface ToolStepStatusClass {
  item: string;
  dot: string;
}

export function toolStepStatusClass(step: ToolStepLike): ToolStepStatusClass {
  const status = step.status;
  const known = status && KNOWN_STATUSES.has(status) ? status : step.success === false ? 'failed' : 'success';
  switch (known) {
    case 'partial':
    case 'timeout':
    case 'cancelled':
      return {
        item: 'chat-progress-item-warning',
        dot: 'chat-progress-dot-warning',
      };
    case 'failed':
      return { item: 'chat-progress-item-danger', dot: 'chat-progress-dot-danger' };
    default:
      return { item: 'chat-progress-item-success', dot: 'chat-progress-dot-success' };
  }
}
