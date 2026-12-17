# -*- coding: utf-8 -*-
"""
Conversation Manager for Agent multi-turn chat.

Manages conversation sessions with TTL, storing message history and context.
"""

import logging
import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, List, Optional

from src.storage import get_db

logger = logging.getLogger(__name__)

# issue #174：恢复摘要只保留最近这些条工具终态，避免超长会话无界增长。
_TOOL_STEPS_SUMMARY_LIMIT = 50


def build_tool_steps_summary(events: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """从进度事件流提取用户可见的工具终态摘要（issue #174）。

    只保留 ``tool_done`` 事件中的工具名、调用标识、终态、时长、端点本地化
    别名与事件自带的固定/白名单安全原因；message 再次经 sanitize 防御性
    清洗后才进入持久边界。原始工具输入、供应商响应与内部 trace 不进入
    摘要。display_name 依赖 SSE 端点对同一事件字典的原地富化（事件对象
    按引用收集，摘要构建于流结束后，别名已可见）。
    """
    from src.utils.sanitize import sanitize_diagnostic_text

    summary: List[Dict[str, Any]] = []
    for event in events:
        if not isinstance(event, dict) or event.get("type") != "tool_done":
            continue
        tool = event.get("tool")
        if not isinstance(tool, str) or not tool:
            continue
        step: Dict[str, Any] = {"tool": tool[:100]}
        display_name = event.get("display_name")
        if isinstance(display_name, str) and display_name.strip():
            step["display_name"] = display_name[:100]
        call_id = event.get("call_id")
        if isinstance(call_id, str) and call_id:
            step["call_id"] = call_id[:100]
        status = event.get("status")
        if isinstance(status, str) and status in {
            "success",
            "partial",
            "failed",
            "timeout",
            "cancelled",
        }:
            step["status"] = status
        duration = event.get("duration")
        if isinstance(duration, (int, float)):
            step["duration"] = round(float(duration), 2)
        message = event.get("message")
        if isinstance(message, str) and message.strip():
            step["message"] = sanitize_diagnostic_text(message, max_length=160)
        summary.append(step)
    return summary[-_TOOL_STEPS_SUMMARY_LIMIT:]


def record_tool_step_events(
    progress_callback: Optional[Callable[[Dict[str, Any]], None]],
) -> tuple[Callable[[Dict[str, Any]], None], List[Dict[str, Any]]]:
    """包装进度回调：原样转发事件并收集完整事件流（issue #174）。

    与 :func:`build_tool_steps_summary` 配套：问股与各专项执行器共用同一
    收集-持久化模式，恢复摘要语义保持一致。
    """
    events: List[Dict[str, Any]] = []

    def recorded(event: Dict[str, Any]) -> None:
        if isinstance(event, dict):
            events.append(event)
        if progress_callback is not None:
            progress_callback(event)

    return recorded, events


@dataclass
class ConversationSession:
    """A single multi-turn conversation session."""
    session_id: str
    context: Dict[str, Any] = field(default_factory=dict)
    created_at: datetime = field(default_factory=datetime.now)
    last_active: datetime = field(default_factory=datetime.now)

    def add_message(
        self,
        role: str,
        content: str,
        steps_summary: Optional[List[Dict[str, Any]]] = None,
    ) -> int:
        """Add a message to the session history."""
        message_id = get_db().save_conversation_message(
            self.session_id, role, content, steps_summary=steps_summary
        )
        self.last_active = datetime.now()
        return message_id

    def update_context(self, key: str, value: Any):
        """Update session context."""
        self.context[key] = value
        self.last_active = datetime.now()

    def get_history(self) -> List[Dict[str, Any]]:
        """Get message history."""
        messages = get_db().get_conversation_history(self.session_id)
        return messages

class ConversationManager:
    """Manages multiple conversation sessions with TTL."""
    
    def __init__(self, ttl_minutes: int = 30):
        self._sessions: Dict[str, ConversationSession] = {}
        self.ttl = timedelta(minutes=ttl_minutes)
        self._lock = threading.RLock()

    def get_or_create(self, session_id: str) -> ConversationSession:
        """Get an existing session or create a new one."""
        with self._lock:
            self._cleanup_expired()

            if session_id not in self._sessions:
                self._sessions[session_id] = ConversationSession(session_id=session_id)
                logger.info(f"Created new conversation session: {session_id}")
            else:
                # Update last active time
                self._sessions[session_id].last_active = datetime.now()

            return self._sessions[session_id]

    def add_message(
        self,
        session_id: str,
        role: str,
        content: str,
        steps_summary: Optional[List[Dict[str, Any]]] = None,
    ) -> int:
        """Add a message to a session."""
        session = self.get_or_create(session_id)
        return session.add_message(role, content, steps_summary=steps_summary)

    def get_history(self, session_id: str) -> List[Dict[str, Any]]:
        """Get message history for a session."""
        session = self.get_or_create(session_id)
        return session.get_history()

    def clear(self, session_id: str):
        """Clear a session."""
        with self._lock:
            if session_id in self._sessions:
                del self._sessions[session_id]
                logger.info(f"Cleared conversation session: {session_id}")
        # We don't delete from DB here to keep history, or we could add a delete method.
        # For now, just clear from memory.

    def _cleanup_expired(self):
        """Remove expired sessions."""
        with self._lock:
            now = datetime.now()
            expired = [
                sid for sid, session in self._sessions.items()
                if now - session.last_active > self.ttl
            ]
            for sid in expired:
                del self._sessions[sid]
                logger.info(f"Cleaned up expired conversation session: {sid}")

# Global instance
conversation_manager = ConversationManager()
