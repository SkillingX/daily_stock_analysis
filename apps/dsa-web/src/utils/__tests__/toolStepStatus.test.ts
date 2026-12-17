import { describe, expect, it } from 'vitest';
import { toolStepStatusClass, toolStepVerb } from '../toolStepStatus';

describe('toolStepVerb (issue #174)', () => {
  it('maps each terminal status to its verb', () => {
    expect(toolStepVerb({ status: 'success' })).toBe('完成');
    expect(toolStepVerb({ status: 'partial' })).toBe('部分成功');
    expect(toolStepVerb({ status: 'failed' })).toBe('失败');
    expect(toolStepVerb({ status: 'timeout' })).toBe('超时');
    expect(toolStepVerb({ status: 'cancelled' })).toBe('已取消');
  });

  it('falls back to the legacy success boolean for old events', () => {
    expect(toolStepVerb({ success: true })).toBe('完成');
    expect(toolStepVerb({ success: false })).toBe('失败');
    expect(toolStepVerb({})).toBe('完成');
  });

  it('treats unknown status strings like the legacy boolean', () => {
    expect(toolStepVerb({ status: 'mystery', success: false })).toBe('失败');
    expect(toolStepVerb({ status: 'mystery', success: true })).toBe('完成');
  });
});

describe('toolStepStatusClass (issue #174)', () => {
  it('uses success style for plain success and danger for failure', () => {
    expect(toolStepStatusClass({ status: 'success' }).item).toBe('chat-progress-item-success');
    expect(toolStepStatusClass({ status: 'failed' }).item).toBe('chat-progress-item-danger');
    expect(toolStepStatusClass({ success: false }).item).toBe('chat-progress-item-danger');
  });

  it('uses warning style for partial, timeout and cancelled', () => {
    for (const status of ['partial', 'timeout', 'cancelled']) {
      expect(toolStepStatusClass({ status }).item).toBe('chat-progress-item-warning');
      expect(toolStepStatusClass({ status }).dot).toBe('chat-progress-dot-warning');
    }
  });
});
