import { create } from 'zustand';
import { agentApi } from '../api/agent';
import type {
  ChatSessionItem,
  ChatSessionMessage,
  ChatStreamRequest,
  PersistedToolStep,
} from '../api/agent';
import {
  getParsedApiError,
  isApiRequestError,
  isParsedApiError,
  type ParsedApiError,
} from '../api/error';
import { generateUUID } from '../utils/uuid';

export interface ProgressStep {
  type: string;
  step?: number;
  tool?: string;
  display_name?: string;
  success?: boolean;
  duration?: number;
  /** issue #174：工具终态与调用标识（与后端 tool_done 事件契约一致）。 */
  call_id?: string;
  status?: import('../api/agent').ToolTerminalStatus;
  message?: string;
  content?: string;
}

/**
 * 把持久化的工具步骤摘要投影回实时步骤形状（issue #174）。
 * 摘要由后端脱敏后挂在本条 assistant 消息上；旧消息没有摘要时返回 undefined，
 * 会话照常可读。
 */
export function toProgressSteps(
  summary: PersistedToolStep[] | undefined,
): ProgressStep[] | undefined {
  if (!Array.isArray(summary) || summary.length === 0) return undefined;
  return summary.map((step) => ({
    type: 'tool_done',
    tool: step.tool,
    display_name: step.display_name,
    call_id: step.call_id,
    status: step.status,
    duration: step.duration,
    message: step.message,
  }));
}

export interface Message {
  id: string;
  role: 'user' | 'assistant';
  content: string;
  skills?: string[];
  skill?: string;
  skillNames?: string[];
  skillName?: string;
  thinkingSteps?: ProgressStep[];
}

export interface StreamMeta {
  skillNames?: string[];
  skillName?: string;
}

type StreamFailureEvent = {
  type: string;
  success?: boolean;
  content?: string;
  error?: unknown;
  message?: unknown;
};

function getFirstMeaningfulStreamError(...candidates: Array<unknown>): unknown {
  for (const candidate of candidates) {
    if (typeof candidate === 'string') {
      if (candidate.trim() !== '') {
        return candidate;
      }
      continue;
    }

    if (candidate != null) {
      return candidate;
    }
  }

  return undefined;
}

function getStreamFailureError(
  event: StreamFailureEvent,
  fallbackMessage: string,
): ParsedApiError {
  return getParsedApiError(
    getFirstMeaningfulStreamError(
      event.error,
      event.message,
      event.content,
      fallbackMessage,
    ),
  );
}

/**
 * 一个聊天 store 实例所需的最小 API 表面。问股的 `agentApi` 与郑希的
 * `zhengxiApi` 都满足此接口，使两个对话页复用同一套 store 逻辑、各自独立实例。
 */
export interface ChatStoreApi {
  chatStream(
    payload: ChatStreamRequest,
    options?: { signal?: AbortSignal },
  ): Promise<Response>;
  getChatSessions(limit?: number): Promise<ChatSessionItem[]>;
  getChatSessionMessages(sessionId: string): Promise<ChatSessionMessage[]>;
}

export interface CreateAgentChatStoreOptions {
  api: ChatStoreApi;
  storageKey: string;
  /** 当前对话页路由，用于跨页完成 badge 判断（如 '/chat'、'/zhengxi'）。 */
  routePath: string;
}

interface AgentChatState {
  messages: Message[];
  loading: boolean;
  progressSteps: ProgressStep[];
  sessionId: string;
  sessions: ChatSessionItem[];
  sessionsLoading: boolean;
  chatError: ParsedApiError | null;
  currentRoute: string;
  completionBadge: boolean;
  hasInitialLoad: boolean;
  abortController: AbortController | null;
}

interface AgentChatActions {
  setCurrentRoute: (path: string) => void;
  clearCompletionBadge: () => void;
  loadSessions: () => Promise<void>;
  loadInitialSession: () => Promise<void>;
  switchSession: (targetSessionId: string) => Promise<void>;
  startNewChat: () => void;
  startStream: (payload: ChatStreamRequest, meta?: StreamMeta) => Promise<void>;
}

/**
 * 创建一个独立的聊天 store 实例。
 *
 * 工厂化是为了让问股与郑希各自持有独立的会话状态（messages / sessions /
 * sessionId / localStorage key），避免单例互相污染。问股实例行为与重构前
 * 完全一致。
 */
export function createAgentChatStore(options: CreateAgentChatStoreOptions) {
  const { api, storageKey, routePath } = options;

  const getInitialSessionId = (): string =>
    typeof localStorage !== 'undefined'
      ? localStorage.getItem(storageKey) || generateUUID()
      : generateUUID();

  return create<AgentChatState & AgentChatActions>((set, get) => ({
    messages: [],
    loading: false,
    progressSteps: [],
    sessionId: getInitialSessionId(),
    sessions: [],
    sessionsLoading: false,
    chatError: null,
    currentRoute: '',
    completionBadge: false,
    hasInitialLoad: false,
    abortController: null,

    setCurrentRoute: (path) => set({ currentRoute: path }),

    clearCompletionBadge: () => set({ completionBadge: false }),

    loadSessions: async () => {
      set({ sessionsLoading: true });
      try {
        const sessions = await api.getChatSessions();
        set({ sessions });
      } catch {
        // Ignore load errors
      } finally {
        set({ sessionsLoading: false });
      }
    },

    loadInitialSession: async () => {
      const { hasInitialLoad } = get();
      if (hasInitialLoad) return;
      set({ hasInitialLoad: true, sessionsLoading: true });

      try {
        const sessionList = await api.getChatSessions();
        set({ sessions: sessionList });

        const savedId = localStorage.getItem(storageKey);
        if (savedId) {
          const sessionExists = sessionList.some((s) => s.session_id === savedId);
          if (sessionExists) {
            const msgs = await api.getChatSessionMessages(savedId);
            if (msgs.length > 0) {
              set({
                messages: msgs.map((m) => {
                  const thinkingSteps = toProgressSteps(m.steps_summary);
                  return {
                    id: m.id,
                    role: m.role,
                    content: m.content,
                    ...(thinkingSteps ? { thinkingSteps } : {}),
                  };
                }),
              });
            }
          } else {
            const newId = generateUUID();
            set({ sessionId: newId });
            localStorage.setItem(storageKey, newId);
          }
        } else {
          localStorage.setItem(storageKey, get().sessionId);
        }
      } catch {
        // Ignore
      } finally {
        set({ sessionsLoading: false });
      }
    },

    switchSession: async (targetSessionId) => {
      const { sessionId, messages, abortController } = get();
      if (targetSessionId === sessionId && messages.length > 0) return;

      abortController?.abort();
      set({
        messages: [],
        sessionId: targetSessionId,
        loading: false,
        progressSteps: [],
        chatError: null,
        abortController: null,
      });
      localStorage.setItem(storageKey, targetSessionId);

      try {
        const msgs = await api.getChatSessionMessages(targetSessionId);
        if (get().sessionId !== targetSessionId) {
          return;
        }
        set({
          messages: msgs.map((m) => {
            const thinkingSteps = toProgressSteps(m.steps_summary);
            return {
              id: m.id,
              role: m.role,
              content: m.content,
              ...(thinkingSteps ? { thinkingSteps } : {}),
            };
          }),
        });
      } catch {
        // Ignore
      }
    },

    startNewChat: () => {
      // Abort any in-flight stream so the old request does not keep running
      get().abortController?.abort();
      const newId = generateUUID();
      set({
        sessionId: newId,
        messages: [],
        loading: false,
        progressSteps: [],
        chatError: null,
        abortController: null,
      });
      localStorage.setItem(storageKey, newId);
    },

    startStream: async (payload, meta) => {
      if (get().loading) return;
      const { abortController: prevAc, sessionId: storeSessionId } = get();
      prevAc?.abort();

      const ac = new AbortController();
      set({ abortController: ac });

      const streamSessionId = payload.session_id || storeSessionId;
      const skillNames = meta?.skillNames?.length
        ? meta.skillNames
        : [meta?.skillName ?? '通用'];
      const skillName = skillNames.join('、');

      const userMessage: Message = {
        id: Date.now().toString(),
        role: 'user',
        content: payload.message,
        skills: payload.skills,
        skill: payload.skills?.[0],
        skillNames,
        skillName,
      };

      set((s) => ({
        messages: [...s.messages, userMessage],
        loading: true,
        progressSteps: [],
        chatError: null,
        sessions: s.sessions.some((x) => x.session_id === streamSessionId)
          ? s.sessions
          : [
              {
                session_id: streamSessionId,
                title: payload.message.slice(0, 60),
                message_count: 1,
                created_at: new Date().toISOString(),
                last_active: new Date().toISOString(),
              },
              ...s.sessions,
            ],
      }));

      try {
        const response = await api.chatStream(payload, { signal: ac.signal });
        const reader = response.body!.getReader();
        const decoder = new TextDecoder();
        let buf = '';
        let finalContent: string | null = null;
        const currentProgressSteps: ProgressStep[] = [];
        const processLine = (line: string) => {
          if (!line.startsWith('data: ')) return;

          const event = JSON.parse(line.slice(6)) as ProgressStep;
          if (event.type === 'done') {
            const doneEvent = event as unknown as StreamFailureEvent;
            if (doneEvent.success === false) {
              throw getStreamFailureError(doneEvent, '大模型调用出错，请检查 API Key 配置');
            }
            finalContent = doneEvent.content ?? '';
            return;
          }

          if (event.type === 'error') {
            throw getStreamFailureError(event as unknown as StreamFailureEvent, '分析出错');
          }

          currentProgressSteps.push(event);
          set((s) => ({ progressSteps: [...s.progressSteps, event] }));
        };

        while (true) {
          const { done, value } = await reader.read();
          if (done) break;
          buf += decoder.decode(value, { stream: true });
          const lines = buf.split('\n');
          buf = lines.pop() ?? '';

          for (const line of lines) {
            try {
              processLine(line);
            } catch (parseErr: unknown) {
              if (isParsedApiError(parseErr) || isApiRequestError(parseErr)) {
                throw parseErr;
              }
            }
          }
        }

        if (buf.trim().startsWith('data: ')) {
          try {
            processLine(buf.trim());
          } catch (parseErr: unknown) {
            if (isParsedApiError(parseErr) || isApiRequestError(parseErr)) {
              throw parseErr;
            }
          }
        }

        const { sessionId: currentSessionId, currentRoute } = get();
        const shouldAppend =
          currentSessionId === streamSessionId && !ac.signal.aborted;

        if (shouldAppend) {
          set((s) => ({
            messages: [
              ...s.messages,
              {
                id: (Date.now() + 1).toString(),
                role: 'assistant',
                content: finalContent || '（无内容）',
                skills: payload.skills,
                skill: payload.skills?.[0],
                skillNames,
                skillName,
                thinkingSteps: [...currentProgressSteps],
              },
            ],
          }));
        }

        if (currentRoute !== routePath) {
          set({ completionBadge: true });
        }
      } catch (error: unknown) {
        if (error instanceof Error && error.name === 'AbortError') {
          // User-initiated abort: silent, no badge
        } else {
          set({ chatError: getParsedApiError(error) });
          const { currentRoute } = get();
          if (currentRoute !== routePath) {
            set({ completionBadge: true });
          }
        }
      } finally {
        const { abortController: currentAc } = get();
        if (currentAc === ac) {
          set({
            loading: false,
            progressSteps: [],
            abortController: null,
          });
        }
        await get().loadSessions();
      }
    },
  }));
}

// 问股实例（行为与工厂化前完全一致）
export const useAgentChatStore = createAgentChatStore({
  api: agentApi,
  storageKey: 'dsa_chat_session_id',
  routePath: '/chat',
});
