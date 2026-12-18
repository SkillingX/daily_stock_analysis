# -*- coding: utf-8 -*-
"""System configuration service for `.env` based settings."""

from __future__ import annotations

import io
import logging
import json
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple
from urllib.parse import urljoin, urlparse, urlunparse

import requests

from src.config import (
    ANSPIRE_LLM_MODEL_DEFAULT,
    SUPPORTED_LLM_CHANNEL_PROTOCOLS,
    Config,
    _get_litellm_provider,
    _uses_direct_env_provider,
    canonicalize_llm_channel_protocol,
    channel_allows_empty_api_key,
    get_configured_llm_models,
    normalize_agent_litellm_model,
    normalize_news_strategy_profile,
    normalize_llm_channel_model,
    llm_channel_effective_api_keys,
    parse_env_bool,
    parse_env_int,
    read_llm_channel_env_fields,
    resolve_news_window_days,
    resolve_llm_channel_protocol,
    setup_env,
)
from src.core.config_manager import ConfigConflictError
from src.core.config_manager import ConfigManager
from src.core.config_registry import (
    build_schema_response,
    get_category_definitions,
    get_field_definition,
    get_registered_field_keys,
)
from src.llm.errors import call_litellm_with_param_recovery
from src.llm.generation_params import (
    apply_litellm_generation_params,
    apply_minimax_reasoning_params,
)
from src.notification_contracts import (
    FEISHU_APP_BOT_ENV_GROUP,
    FEISHU_WEBHOOK_ENV_GROUP,
    is_feishu_app_bot_env_configured,
    is_feishu_static_env_configured,
)
from src.notification_noise import validate_notification_timezone
from src.notification_sender.gotify_sender import resolve_gotify_message_endpoint
from src.notification_sender.ntfy_sender import resolve_ntfy_endpoint

logger = logging.getLogger(__name__)


class ConfigValidationError(Exception):
    """Raised when one or more submitted fields fail validation."""

    def __init__(self, issues: List[Dict[str, Any]]):
        super().__init__("Configuration validation failed")
        self.issues = issues


# ConfigConflictError 从 src.core.config_manager 单类 re-export：
# `SystemConfigService.update` 的锁外预检查与 `ConfigManager.apply_updates`
# 的锁内 CAS 抛出同一异常类型，既有导入点（API 端点等）捕获的类与
# lock 时冲突实际抛出的类保持一致，不会把真实冲突漏成 500。


class ConfigImportError(Exception):
    """Raised when an imported `.env` payload is invalid."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class ConfigExportError(Exception):
    """Raised when an export cannot be proven free of deployment-only secrets.

    导出契约是「宁可拒绝、不得携带未过滤内容」：当 dotenv 解析失败、span
    序列不完整、或畸形语句中可能携带 deployment-only 键时，导出显式失败
    （错误消息只含安全语义，绝不含原始语句/配置值/异常原因链）。
    """

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


@dataclass(frozen=True)
class _LLMDiagnostic:
    """Internal structured diagnosis for LLM test and discovery failures."""

    error_code: str
    retryable: bool
    message: str
    reason: Optional[str] = None
    details: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class StockListMutation:
    """STOCK_LIST 一次幂等合并突变的逐码结果。"""

    final_codes: List[str]
    added: Tuple[str, ...] = ()
    duplicates: Tuple[str, ...] = ()
    removed: Tuple[str, ...] = ()
    not_present: Tuple[str, ...] = ()


def watchlist_match_key(code: str) -> str:
    """自选码等价键：去交易所前缀/后缀；裸 5 位港股归一为 HK 前缀形。"""
    from data_provider.base import normalize_stock_code

    normalized = normalize_stock_code(code.strip())
    if re.fullmatch(r"\d{5}", normalized):
        return f"HK{normalized}"
    return normalized.upper()


class SystemConfigService:
    """Service layer for reading, validating, and updating runtime configuration."""

    _LLM_CAPABILITY_ORDER: Tuple[str, ...] = ("json", "tools", "stream", "vision")
    _LLM_STREAM_CHUNK_LIMIT = 8
    _WEB_SETTINGS_LLM_CHANNEL_SUPPORT_KEY_RE = re.compile(
        r"^LLM_([A-Z0-9_]+)_(PROTOCOL|BASE_URL|API_KEY|API_KEYS|MODELS|EXTRA_HEADERS|ENABLED)$"
    )
    _LLM_CAPABILITY_PROBE_IMAGE = (
        "data:image/png;base64,"
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/p9sAAAAASUVORK5CYII="
    )

    _DISPLAY_KEY_ALIASES: Dict[str, Tuple[str, ...]] = {
        "AGENT_SKILL_DIR": ("AGENT_SKILL_DIR", "AGENT_STRATEGY_DIR"),
        "AGENT_SKILL_AUTOWEIGHT": (
            "AGENT_SKILL_AUTOWEIGHT",
            "AGENT_STRATEGY_AUTOWEIGHT",
        ),
        "AGENT_SKILL_ROUTING": ("AGENT_SKILL_ROUTING", "AGENT_STRATEGY_ROUTING"),
    }
    _DISPLAY_VALUE_ALIASES: Dict[str, Dict[str, str]] = {
        "AGENT_ORCHESTRATOR_MODE": {
            "strategy": "specialist",
            "skill": "specialist",
        }
    }
    _SERVER_MASKED_CONFIG_KEYS: Set[str] = {
        "CHOICE_USERNAME",
        "CHOICE_PASSWORD",
        "IFIND_MCP_TOKEN",
        "IFIND_HTTP_REFRESH_TOKEN",
        "SECTOR_EASTMONEY_PROXY_URL",
        "TAVILY_API_KEYS",
        "ALPHASIFT_INSTALL_SPEC",
        "LLM_USAGE_HMAC_SECRET",
    }
    # 导出（export_env / export_desktop_env 备份）中整体剔除的 deployment-only
    # 键：这类键只属于部署侧凭据注入（.env/平台环境），不得进入可下载/可同步
    # 的备份载荷。get/schema 掩码只管展示；导出是完整 .env 副本，必须以
    # dotenv 语法感知的方式按**完整赋值 span** 剔除（见
    # _strip_excluded_env_assignments），不能用物理行切分近似。
    _EXPORT_EXCLUDED_ENV_KEYS: frozenset = frozenset({"SECTOR_EASTMONEY_PROXY_URL"})
    _NOTIFICATION_TEST_CHANNELS: Tuple[str, ...] = (
        "wechat",
        "feishu",
        "telegram",
        "email",
        "pushover",
        "ntfy",
        "gotify",
        "pushplus",
        "serverchan3",
        "custom",
        "discord",
        "slack",
        "astrbot",
    )
    _NOTIFICATION_TEST_KEY_MAP: Dict[str, Tuple[str, str]] = {
        "WECHAT_WEBHOOK_URL": ("wechat_webhook_url", "string"),
        "WECHAT_MSG_TYPE": ("wechat_msg_type", "string"),
        "WECHAT_MAX_BYTES": ("wechat_max_bytes", "int"),
        "FEISHU_WEBHOOK_URL": ("feishu_webhook_url", "string"),
        "FEISHU_WEBHOOK_SECRET": ("feishu_webhook_secret", "string"),
        "FEISHU_WEBHOOK_KEYWORD": ("feishu_webhook_keyword", "string"),
        "FEISHU_MAX_BYTES": ("feishu_max_bytes", "int"),
        "FEISHU_APP_ID": ("feishu_app_id", "string"),
        "FEISHU_APP_SECRET": ("feishu_app_secret", "string"),
        "FEISHU_CHAT_ID": ("feishu_chat_id", "string"),
        "FEISHU_RECEIVE_ID_TYPE": ("feishu_receive_id_type", "string"),
        "FEISHU_DOMAIN": ("feishu_domain", "string"),
        "TELEGRAM_BOT_TOKEN": ("telegram_bot_token", "string"),
        "TELEGRAM_CHAT_ID": ("telegram_chat_id", "string"),
        "TELEGRAM_MESSAGE_THREAD_ID": ("telegram_message_thread_id", "string"),
        "EMAIL_SENDER": ("email_sender", "string"),
        "EMAIL_SENDER_NAME": ("email_sender_name", "string"),
        "EMAIL_PASSWORD": ("email_password", "string"),
        "EMAIL_RECEIVERS": ("email_receivers", "csv"),
        "PUSHOVER_USER_KEY": ("pushover_user_key", "string"),
        "PUSHOVER_API_TOKEN": ("pushover_api_token", "string"),
        "NTFY_URL": ("ntfy_url", "string"),
        "NTFY_TOKEN": ("ntfy_token", "string"),
        "GOTIFY_URL": ("gotify_url", "string"),
        "GOTIFY_TOKEN": ("gotify_token", "string"),
        "PUSHPLUS_TOKEN": ("pushplus_token", "string"),
        "PUSHPLUS_TOPIC": ("pushplus_topic", "string"),
        "SERVERCHAN3_SENDKEY": ("serverchan3_sendkey", "string"),
        "CUSTOM_WEBHOOK_URLS": ("custom_webhook_urls", "csv"),
        "CUSTOM_WEBHOOK_BEARER_TOKEN": ("custom_webhook_bearer_token", "string"),
        "CUSTOM_WEBHOOK_BODY_TEMPLATE": ("custom_webhook_body_template", "string"),
        "WEBHOOK_VERIFY_SSL": ("webhook_verify_ssl", "bool"),
        "DISCORD_WEBHOOK_URL": ("discord_webhook_url", "string"),
        "DISCORD_BOT_TOKEN": ("discord_bot_token", "string"),
        "DISCORD_MAIN_CHANNEL_ID": ("discord_main_channel_id", "string"),
        "DISCORD_CHANNEL_ID": ("discord_main_channel_id", "string"),
        "DISCORD_MAX_WORDS": ("discord_max_words", "int"),
        "SLACK_WEBHOOK_URL": ("slack_webhook_url", "string"),
        "SLACK_BOT_TOKEN": ("slack_bot_token", "string"),
        "SLACK_CHANNEL_ID": ("slack_channel_id", "string"),
        "ASTRBOT_URL": ("astrbot_url", "string"),
        "ASTRBOT_TOKEN": ("astrbot_token", "string"),
    }
    _NOTIFICATION_REQUIRED_KEY_GROUPS: Dict[str, Tuple[Tuple[str, ...], ...]] = {
        "wechat": (("WECHAT_WEBHOOK_URL",),),
        "feishu": (FEISHU_WEBHOOK_ENV_GROUP, FEISHU_APP_BOT_ENV_GROUP),
        "telegram": (("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"),),
        "email": (("EMAIL_SENDER", "EMAIL_PASSWORD"),),
        "pushover": (("PUSHOVER_USER_KEY", "PUSHOVER_API_TOKEN"),),
        "ntfy": (("NTFY_URL",),),
        "gotify": (("GOTIFY_URL", "GOTIFY_TOKEN"),),
        "pushplus": (("PUSHPLUS_TOKEN",),),
        "serverchan3": (("SERVERCHAN3_SENDKEY",),),
        "custom": (("CUSTOM_WEBHOOK_URLS",),),
        "discord": (
            ("DISCORD_WEBHOOK_URL",),
            ("DISCORD_BOT_TOKEN", "DISCORD_MAIN_CHANNEL_ID"),
            ("DISCORD_BOT_TOKEN", "DISCORD_CHANNEL_ID"),
        ),
        "slack": (("SLACK_WEBHOOK_URL",), ("SLACK_BOT_TOKEN", "SLACK_CHANNEL_ID")),
        "astrbot": (("ASTRBOT_URL",),),
    }
    _NOTIFICATION_TEST_TARGET_KEYS: Dict[str, Tuple[str, ...]] = {
        "wechat": ("WECHAT_WEBHOOK_URL",),
        "feishu": FEISHU_WEBHOOK_ENV_GROUP + FEISHU_APP_BOT_ENV_GROUP,
        "telegram": ("TELEGRAM_BOT_TOKEN",),
        "email": ("EMAIL_RECEIVERS", "EMAIL_SENDER"),
        "pushover": ("PUSHOVER_USER_KEY",),
        "ntfy": ("NTFY_URL",),
        "gotify": ("GOTIFY_URL",),
        "pushplus": ("PUSHPLUS_TOPIC",),
        "serverchan3": ("SERVERCHAN3_SENDKEY",),
        "custom": ("CUSTOM_WEBHOOK_URLS",),
        "discord": (
            "DISCORD_WEBHOOK_URL",
            "DISCORD_MAIN_CHANNEL_ID",
            "DISCORD_CHANNEL_ID",
        ),
        "slack": ("SLACK_WEBHOOK_URL", "SLACK_CHANNEL_ID"),
        "astrbot": ("ASTRBOT_URL",),
    }

    def __init__(self, manager: Optional[ConfigManager] = None):
        self._manager = manager or ConfigManager()

    def get_schema(self) -> Dict[str, Any]:
        """Return grouped schema metadata for UI rendering."""
        return build_schema_response()

    @staticmethod
    def _reload_runtime_singletons() -> None:
        """Reset runtime singleton services after config reload."""
        from src.agent.tools.data_tools import reset_fetcher_manager
        from src.search_service import reset_search_service

        reset_fetcher_manager()
        reset_search_service()

    @classmethod
    def _normalize_display_value(cls, key: str, value: str) -> str:
        alias_map = cls._DISPLAY_VALUE_ALIASES.get(key.upper())
        if not alias_map:
            return value
        return alias_map.get(value.strip().lower(), value)

    @classmethod
    def _build_display_config_map(
        cls, raw_config_map: Dict[str, str]
    ) -> Dict[str, str]:
        raw_upper = {key.upper(): value for key, value in raw_config_map.items()}
        aliased_keys = {
            alias
            for candidates in cls._DISPLAY_KEY_ALIASES.values()
            for alias in candidates
        }
        display_map: Dict[str, str] = {}

        for key, value in raw_upper.items():
            if key in aliased_keys:
                continue
            display_map[key] = cls._normalize_display_value(key, value)

        for canonical_key, candidates in cls._DISPLAY_KEY_ALIASES.items():
            canonical_env_key = candidates[0]
            if canonical_env_key in raw_upper:
                display_map[canonical_key] = cls._normalize_display_value(
                    canonical_key,
                    raw_upper[canonical_env_key],
                )
                continue

            selected_value: Optional[str] = None
            candidate_seen = False
            for candidate_key in candidates[1:]:
                if candidate_key not in raw_upper:
                    continue
                candidate_seen = True
                candidate_value = raw_upper[candidate_key]
                if candidate_value:
                    selected_value = candidate_value
                    break
            if candidate_seen:
                if selected_value is None:
                    for candidate_key in candidates[1:]:
                        if candidate_key in raw_upper:
                            selected_value = raw_upper[candidate_key]
                            break
                if selected_value is None:
                    selected_value = ""
                display_map[canonical_key] = cls._normalize_display_value(
                    canonical_key,
                    selected_value,
                )

        return display_map

    @staticmethod
    def _resolve_display_value(
        raw_value: str, field_schema: Dict[str, Any], raw_value_exists: bool
    ) -> str:
        if raw_value_exists:
            return raw_value

        if field_schema.get("ui_control") == "switch" and raw_value:
            return raw_value

        if field_schema.get("ui_control") == "switch":
            default_value = field_schema.get("default_value")
            if isinstance(default_value, str) and default_value:
                return default_value

        return raw_value

    @classmethod
    def _get_schema_config_keys(
        cls, config_map: Dict[str, str], registered_keys: Set[str]
    ) -> Set[str]:
        """Return keys needed by the Web schema payload.

        Ordinary settings must be registry-backed. LLM channel detail keys are
        kept only as editor support data for channels declared in LLM_CHANNELS.
        """
        keys = set(registered_keys)
        channel_names = {
            segment.strip().upper()
            for segment in config_map.get("LLM_CHANNELS", "").split(",")
            if segment.strip()
        }
        if not channel_names:
            return keys

        for key in config_map:
            match = cls._WEB_SETTINGS_LLM_CHANNEL_SUPPORT_KEY_RE.match(key)
            if match and match.group(1) in channel_names:
                keys.add(key)

        return keys

    @classmethod
    def _build_runtime_display_config_map(
        cls, saved_config_map: Dict[str, str]
    ) -> Dict[str, str]:
        """Return Web settings values injected through the process environment.

        Docker ``env_file`` / ``--env-file`` only populate process environment
        variables; they do not create an active ``.env`` file inside the
        container. Use these values as display fallbacks so Settings can show
        startup-injected config without letting it override later WebUI saves.
        """
        registered_keys = {key.upper() for key in get_registered_field_keys()}
        channel_names = {
            segment.strip().upper()
            for raw_channels in (
                saved_config_map.get("LLM_CHANNELS", ""),
                os.environ.get("LLM_CHANNELS", ""),
            )
            for segment in raw_channels.split(",")
            if segment.strip()
        }
        runtime_map: Dict[str, str] = {}

        for raw_key, raw_value in os.environ.items():
            key = str(raw_key).upper()
            llm_channel_match = cls._WEB_SETTINGS_LLM_CHANNEL_SUPPORT_KEY_RE.match(key)
            if key in registered_keys or (
                llm_channel_match and llm_channel_match.group(1) in channel_names
            ):
                runtime_map[key] = "" if raw_value is None else str(raw_value)

        return cls._build_display_config_map(runtime_map)

    def _read_effective_config_snapshot(
        self,
    ) -> Tuple[Dict[str, str], Dict[str, str], str, Optional[str]]:
        """一次 ``read_snapshot`` 快照上的 effective 合并（saved-first + runtime fallback）。

        返回（合并后 config_map, 仅保存值 saved_config_map, config_version,
        updated_at）。设置页 GET 显示与 ``mutate_stock_list`` 基准列表共用
        同一合并语义，避免 Docker 运行时注入值的解析规则在两个入口间漂移。
        """
        saved_raw_map, config_version, updated_at = self._manager.read_snapshot(
            interpolate=False
        )
        saved_config_map = self._build_display_config_map(saved_raw_map)
        runtime_config_map = self._build_runtime_display_config_map(saved_config_map)
        config_map = {
            **runtime_config_map,
            **saved_config_map,
        }
        return config_map, saved_config_map, config_version, updated_at

    def get_config(
        self, include_schema: bool = True, mask_token: str = "******"
    ) -> Dict[str, Any]:
        """Return display config values with mask metadata for server-masked fields."""
        # 内容与版本/更新时间在同一次锁内快照；schema/items 构建在锁外。
        config_map, saved_config_map, config_version, updated_at = (
            self._read_effective_config_snapshot()
        )
        registered_keys = set(get_registered_field_keys())
        all_keys = set(config_map.keys()) | registered_keys
        if include_schema:
            all_keys = self._get_schema_config_keys(config_map, registered_keys)

        category_orders = {
            item["category"]: item["display_order"]
            for item in get_category_definitions()
        }

        schema_by_key: Dict[str, Dict[str, Any]] = {
            key: get_field_definition(key, config_map.get(key, "")) for key in all_keys
        }

        items: List[Dict[str, Any]] = []
        for key in all_keys:
            raw_value_exists = key in saved_config_map
            raw_value = config_map.get(key, "")
            field_schema = schema_by_key[key]
            display_value = self._resolve_display_value(
                raw_value, field_schema, raw_value_exists
            )
            is_masked = False
            if key in self._SERVER_MASKED_CONFIG_KEYS and display_value:
                display_value = mask_token
                is_masked = True
            item: Dict[str, Any] = {
                "key": key,
                "value": display_value,
                "raw_value_exists": raw_value_exists,
                "is_masked": is_masked,
            }
            if include_schema:
                item["schema"] = field_schema
            items.append(item)

        items.sort(
            key=lambda item: (
                category_orders.get(
                    schema_by_key[item["key"]].get("category", "uncategorized"), 999
                ),
                schema_by_key[item["key"]].get("display_order", 9999),
                item["key"],
            )
        )

        return {
            "config_version": config_version,
            "mask_token": mask_token,
            "items": items,
            "updated_at": updated_at,
        }

    def validate(
        self, items: Sequence[Dict[str, str]], mask_token: str = "******"
    ) -> Dict[str, Any]:
        """Validate submitted items without writing to `.env`."""
        issues = self._collect_issues(items=items, mask_token=mask_token)
        valid = not any(issue["severity"] == "error" for issue in issues)
        return {
            "valid": valid,
            "issues": issues,
        }

    def test_notification_channel(
        self,
        *,
        channel: str,
        items: Sequence[Dict[str, str]],
        mask_token: str = "******",
        title: str = "DSA 通知测试",
        content: str = "这是一条来自 DSA Web 设置页的通知测试消息。",
        timeout_seconds: float = 20.0,
    ) -> Dict[str, Any]:
        """Send one real notification test without persisting submitted values."""
        normalized_channel = (channel or "").strip().lower()
        if normalized_channel not in self._NOTIFICATION_TEST_CHANNELS:
            raise ValueError(f"Unsupported notification channel: {channel}")

        effective_map = self._build_notification_test_effective_map(
            items=items,
            mask_token=mask_token,
        )
        missing = self._get_missing_notification_test_keys(
            normalized_channel, effective_map
        )
        if missing:
            return self._build_notification_test_result(
                success=False,
                message=f"通知渠道配置不完整，缺少: {', '.join(missing)}",
                error_code="config_missing",
                stage="config_validation",
                retryable=False,
                latency_ms=None,
                attempts=[],
            )
        invalid_message = self._get_invalid_notification_test_config_message(
            normalized_channel,
            effective_map,
        )
        if invalid_message:
            return self._build_notification_test_result(
                success=False,
                message=invalid_message,
                error_code="config_invalid",
                stage="config_validation",
                retryable=False,
                latency_ms=None,
                attempts=[],
            )

        config = self._build_notification_test_config(effective_map)
        try:
            return self._dispatch_notification_test(
                channel=normalized_channel,
                config=config,
                effective_map=effective_map,
                title=title.strip(),
                content=content.strip(),
                timeout_seconds=float(timeout_seconds),
            )
        except Exception as exc:
            logger.warning(
                "Notification channel test failed for %s: %s", normalized_channel, exc
            )
            error_code, retryable = self._classify_notification_exception(exc)
            return self._build_notification_test_result(
                success=False,
                message=f"通知测试异常: {exc}",
                error_code=error_code,
                stage="notification_send",
                retryable=retryable,
                latency_ms=None,
                attempts=[
                    {
                        "channel": normalized_channel,
                        "success": False,
                        "message": str(exc),
                        "target": self._resolve_notification_test_target(
                            normalized_channel, effective_map
                        ),
                        "error_code": error_code,
                        "stage": "notification_send",
                        "retryable": retryable,
                        "latency_ms": None,
                    }
                ],
            )

    def get_setup_status(self) -> Dict[str, Any]:
        """Return read-only first-run setup status without mutating runtime state."""
        effective_map = self._build_setup_effective_config_map()
        llm_check = self._build_setup_primary_llm_check(effective_map)
        agent_check = self._build_setup_agent_llm_check(effective_map, llm_check)
        checks = [
            llm_check,
            agent_check,
            self._build_setup_stock_list_check(effective_map),
            self._build_setup_notification_check(effective_map),
            self._build_setup_storage_check(effective_map),
        ]

        required_missing = [
            check["key"]
            for check in checks
            if check["required"] and check["status"] == "needs_action"
        ]
        return {
            "is_complete": not required_missing,
            "ready_for_smoke": not required_missing,
            "required_missing_keys": required_missing,
            "next_step_key": required_missing[0] if required_missing else None,
            "checks": checks,
        }

    def export_env(self) -> Dict[str, Any]:
        """Return the active `.env` content for backup, minus deployment-only keys.

        ``_EXPORT_EXCLUDED_ENV_KEYS`` 中的键以 dotenv 语法感知方式按**完整赋值
        span** 剔除（含 ``export`` 前缀、单引号键、完整多行引号值、重复赋值，
        以及顶层历史注释赋值行）：deployment-only 凭据只属于部署侧，备份载荷
        不得携带。与 ConfigManager 同一解析引擎定位 span；其余内容**逐字节**
        保留（含无关多行引号值内的赋值形注释、U+2028、无尾换行），导入/备份
        语义不变。
        """
        if self._manager.env_path.exists():
            content = self._manager.env_path.read_text(encoding="utf-8")
        else:
            content = ""
        content = self._strip_excluded_env_assignments(content)
        return {
            "content": content,
            "config_version": self._manager.get_config_version(),
            "updated_at": self._manager.get_updated_at(),
        }

    _EXCLUDED_COMMENTED_ASSIGNMENT_RE = re.compile(
        r"^\s*#\s*(?:export\s+)?[\"']?([A-Za-z_][A-Za-z0-9_]*)[\"']?\s*="
    )

    def _strip_excluded_env_assignments(self, content: str) -> str:
        """按完整 dotenv 赋值 span 重组导出内容；无法证明已剔除则显式失败。

        用与 :meth:`ConfigManager.read_config_map` 同一解析引擎
        （``dotenv.parser.parse_stream``）枚举绑定，**直接按
        ``binding.original.string`` 的先后序列重组输出**（绑定原文序列恰好
        拼接回整个输入；BOM 由 Reader 剥离、在输出端原样保留）：

        - 正常赋值（``key`` 非 None）：键 Token（dotenv 保留键名两侧引号，
          剥离后大小写不敏感）命中 deployment 键 → 整个 span 剔除；
        - 注释/空白块（``key=None`` 且非 error）：其中匹配 deployment 键的
          注释赋值行按行剔除，其余逐字节保留；
        - **畸形语句（``binding.error=True``）**：dotenv 无法给出键语义——
          span 内出现任何 deployment 键名（大小写不敏感）即视为可能携带其
          凭证，无法建立「已安全剔除」→ 抛 :class:`ConfigExportError` 拒绝
          导出（fail-closed）；不含 deployment 键名的无关畸形 span 原样保留。

        解析异常、span 序列与输入不完全对应等任何无法建立安全剔除的情形
        一律 fail-closed 拒绝导出，**绝不返回未过滤原文**；错误消息只含
        安全语义（不含原始语句/配置值/异常原因链）。不重排行、不追加换行、
        不规范化任何字符；无关多行值内部的赋值形注释位于值 span 内，天然
        不受影响。
        """
        if not content or not content.strip() or not self._EXPORT_EXCLUDED_ENV_KEYS:
            return content
        from dotenv.parser import parse_stream

        excluded = [key.upper() for key in self._EXPORT_EXCLUDED_ENV_KEYS]
        bom = "\ufeff" if content.startswith("\ufeff") else ""
        body = content[len(bom):]
        pieces: List[str] = [bom]
        try:
            covered = 0
            for binding in parse_stream(io.StringIO(body)):
                original = binding.original.string
                covered += len(original)
                if binding.error:
                    # 畸形语句（普通编辑错误：未闭合引号/尾随垃圾等）：
                    # 无法建立键语义，deployment 键名出现即拒绝导出
                    upper_span = original.upper()
                    if any(name in upper_span for name in excluded):
                        raise ConfigExportError(
                            "配置导出被拒绝：.env 中存在无法安全剔除的"
                            "部署专用配置项（.env 存在语法错误），请修正"
                            " .env 语法后重试")
                    pieces.append(original)
                    continue
                if binding.key is not None:
                    key_token = str(binding.key).strip().strip("\"'").upper()
                    if key_token in excluded:
                        continue  # 剔除完整赋值 span
                    pieces.append(original)
                    continue
                # key=None 且非 error：注释/空白块。只剔除其中匹配 deployment
                # 键的注释赋值行（仅按 "\n" 切分，行内 U+2028 等字符原样保留）。
                pieces.append(self._strip_commented_assignments(original, excluded))
            if covered != len(body):
                # 绑定序列未完整覆盖输入（无法证明剔除完整性）→ fail-closed
                raise ConfigExportError(
                    "配置导出被拒绝：.env 解析结果不完整，为避免部署专用"
                    "配置项意外泄漏已拒绝本次导出")
        except ConfigExportError:
            raise
        except Exception:
            raise ConfigExportError(
                "配置导出被拒绝：.env 解析失败，为避免部署专用配置项意外"
                "泄漏已拒绝本次导出") from None
        return "".join(pieces)

    def _strip_commented_assignments(self, block: str,
                                     excluded: List[str]) -> str:
        """注释/空白块中剔除 deployment 键的注释赋值行，其余逐字节保留。"""
        kept: List[str] = []
        lines = block.split("\n")
        for index, line in enumerate(lines):
            match = self._EXCLUDED_COMMENTED_ASSIGNMENT_RE.match(line)
            if match and match.group(1).upper() in excluded:
                continue
            kept.append(line)
            if index < len(lines) - 1:
                kept.append("\n")
        return "".join(kept)

    def export_desktop_env(self) -> Dict[str, Any]:
        """Return the raw active `.env` content for desktop backup compatibility."""
        return self.export_env()

    def import_env(
        self,
        *,
        config_version: str,
        content: str,
        reload_now: bool = True,
    ) -> Dict[str, Any]:
        """Merge imported `.env` assignments into the active config."""
        current_version = self._manager.get_config_version()
        if current_version != config_version:
            raise ConfigConflictError(current_version=current_version)

        updates = self._parse_imported_env_content(content)
        return self.update(
            config_version=config_version,
            items=updates,
            mask_token="__DSA_IMPORT_LITERAL_MASK__",
            reload_now=reload_now,
        )

    def import_desktop_env(
        self,
        *,
        config_version: str,
        content: str,
        reload_now: bool = True,
    ) -> Dict[str, Any]:
        """Merge imported `.env` assignments for desktop backup compatibility."""
        return self.import_env(
            config_version=config_version,
            content=content,
            reload_now=reload_now,
        )

    def discover_llm_channel_models(
        self,
        *,
        name: str,
        protocol: str,
        base_url: str,
        api_key: str,
        models: Sequence[str] = (),
        timeout_seconds: float = 20.0,
    ) -> Dict[str, Any]:
        """Discover available models from an OpenAI-compatible `/models` endpoint."""
        channel_name = name.strip() or "channel"
        existing_models = [str(m).strip() for m in models if str(m).strip()]
        validation_issues, resolved_protocol = self._validate_llm_channel_connection(
            channel_name=channel_name,
            protocol_value=protocol,
            base_url_value=base_url,
            api_key_value=api_key,
            model_values=existing_models,
            field_prefix="discover_channel",
            require_base_url=True,
        )
        if not resolved_protocol and existing_models:
            resolved_protocol = resolve_llm_channel_protocol(
                protocol,
                base_url=base_url,
                models=existing_models,
                channel_name=channel_name,
            )
        errors = [issue for issue in validation_issues if issue["severity"] == "error"]
        if errors:
            return self._build_llm_channel_result(
                success=False,
                message="LLM channel configuration is invalid",
                error=errors[0]["message"],
                stage="model_discovery",
                error_code="invalid_config",
                retryable=False,
                details={
                    "issue_key": errors[0]["key"],
                    "issue_code": errors[0]["code"],
                    "reason": errors[0]["code"],
                },
                resolved_protocol=resolved_protocol or None,
                models=[],
                latency_ms=None,
            )

        if resolved_protocol not in {"openai", "deepseek"}:
            return self._build_llm_channel_result(
                success=False,
                message="Model discovery is not supported for this protocol",
                error=(
                    f"LLM channel '{channel_name}' protocol '{resolved_protocol}' "
                    "does not support /models discovery yet"
                ),
                stage="model_discovery",
                error_code="unsupported_protocol",
                retryable=False,
                details={"protocol": resolved_protocol or None},
                resolved_protocol=resolved_protocol or None,
                models=[],
                latency_ms=None,
            )

        api_keys = [
            segment.strip() for segment in api_key.split(",") if segment.strip()
        ]
        selected_api_key = api_keys[0] if api_keys else ""
        request_headers = {"Accept": "application/json"}
        if selected_api_key:
            request_headers["Authorization"] = f"Bearer {selected_api_key}"

        try:
            models_url = self._build_llm_models_url(base_url)
        except ValueError as exc:
            return self._build_llm_channel_result(
                success=False,
                message="LLM channel configuration is invalid",
                error=str(exc),
                stage="model_discovery",
                error_code="invalid_config",
                retryable=False,
                details={
                    "issue_key": "discover_channel_BASE_URL",
                    "issue_code": "invalid_url",
                    "reason": "invalid_url",
                },
                resolved_protocol=resolved_protocol or None,
                models=[],
                latency_ms=None,
            )

        try:
            started_at = time.perf_counter()
            response = requests.get(
                models_url,
                headers=request_headers,
                timeout=max(5.0, float(timeout_seconds)),
                allow_redirects=False,
            )
            latency_ms = int((time.perf_counter() - started_at) * 1000)
        except requests.RequestException as exc:
            logger.warning(
                "LLM channel model discovery failed for %s: %s", channel_name, exc
            )
            diagnostic = self._classify_llm_exception(exc)
            return self._build_llm_channel_result(
                success=False,
                message=diagnostic.message,
                error=str(exc),
                stage="model_discovery",
                error_code=diagnostic.error_code,
                retryable=diagnostic.retryable,
                details=self._merge_llm_diagnostic_details(
                    {"endpoint": models_url}, diagnostic
                ),
                resolved_protocol=resolved_protocol or None,
                models=[],
                latency_ms=None,
            )

        if 300 <= response.status_code < 400:
            return self._build_llm_channel_result(
                success=False,
                message="Model discovery request was redirected",
                error="Redirect responses are not allowed for model discovery",
                stage="model_discovery",
                error_code="network_error",
                retryable=False,
                details={"endpoint": models_url, "http_status": response.status_code},
                resolved_protocol=resolved_protocol or None,
                models=[],
                latency_ms=latency_ms,
            )

        if not response.ok:
            error_text = self._extract_llm_discovery_error(response)
            diagnostic = self._classify_llm_http_error(
                status_code=response.status_code,
                error_text=error_text,
            )
            return self._build_llm_channel_result(
                success=False,
                message=diagnostic.message,
                error=error_text,
                stage="model_discovery",
                error_code=diagnostic.error_code,
                retryable=diagnostic.retryable,
                details=self._merge_llm_diagnostic_details(
                    {"endpoint": models_url, "http_status": response.status_code},
                    diagnostic,
                ),
                resolved_protocol=resolved_protocol or None,
                models=[],
                latency_ms=latency_ms,
            )

        try:
            payload = response.json()
        except ValueError:
            return self._build_llm_channel_result(
                success=False,
                message="Model discovery returned invalid JSON",
                error="The /models endpoint did not return valid JSON",
                stage="response_parse",
                error_code="format_error",
                retryable=False,
                details={
                    "endpoint": models_url,
                    "http_status": response.status_code,
                    "reason": "non_json",
                },
                resolved_protocol=resolved_protocol or None,
                models=[],
                latency_ms=latency_ms,
            )

        models = self._extract_discovered_llm_models(payload)
        if not models:
            return self._build_llm_channel_result(
                success=False,
                message="Model discovery returned no models",
                error="The /models endpoint did not return any model IDs",
                stage="response_parse",
                error_code="empty_response",
                retryable=False,
                details={
                    "endpoint": models_url,
                    "http_status": response.status_code,
                    "reason": "empty_models",
                },
                resolved_protocol=resolved_protocol or None,
                models=[],
                latency_ms=latency_ms,
            )

        return self._build_llm_channel_result(
            success=True,
            message="LLM channel model discovery succeeded",
            error=None,
            stage="model_discovery",
            error_code=None,
            retryable=False,
            details={"endpoint": models_url, "model_count": len(models)},
            resolved_protocol=resolved_protocol or None,
            models=models,
            latency_ms=latency_ms,
        )

    def test_llm_channel(
        self,
        *,
        name: str,
        protocol: str,
        base_url: str,
        api_key: str,
        models: Sequence[str],
        enabled: bool = True,
        timeout_seconds: float = 20.0,
        capability_checks: Sequence[str] = (),
        transport: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Run a minimal completion call against one channel definition.

        ``transport`` 省略时跟随运行时生效配置（与普通分析同一路径选择）；
        显式传 ``litellm`` / ``native`` 可在保存前对比预检两种路径。
        """
        requested_transport = str(transport or "").strip().lower()
        if requested_transport not in {"litellm", "native"}:
            requested_transport = (
                "native"
                if Config.get_instance().llm_native_transport == "native"
                else "litellm"
            )
        requested_capabilities = self._normalize_llm_capability_checks(
            capability_checks
        )
        raw_models = [str(model).strip() for model in models if str(model).strip()]
        channel_name = name.strip() or "channel"
        validation_issues = self._validate_llm_channel_definition(
            channel_name=channel_name,
            protocol_value=protocol,
            base_url_value=base_url,
            api_key_value=api_key,
            model_values=raw_models,
            enabled=enabled,
            field_prefix="test_channel",
            require_complete=True,
        )
        errors = [issue for issue in validation_issues if issue["severity"] == "error"]
        if errors:
            return self._build_llm_channel_result(
                success=False,
                message="LLM channel configuration is invalid",
                error=errors[0]["message"],
                stage="chat_completion",
                error_code="invalid_config",
                retryable=False,
                details={
                    "issue_key": errors[0]["key"],
                    "issue_code": errors[0]["code"],
                    "reason": errors[0]["code"],
                },
                resolved_protocol=None,
                resolved_model=None,
                latency_ms=None,
                capability_results=self._build_skipped_capability_results(
                    requested_capabilities,
                    "base_test_failed",
                    "Skipped because the base channel test did not pass",
                ),
            )

        resolved_protocol = resolve_llm_channel_protocol(
            protocol, base_url=base_url, models=raw_models, channel_name=name
        )
        resolved_models = [
            normalize_llm_channel_model(model, resolved_protocol, base_url)
            for model in raw_models
        ]
        resolved_model = resolved_models[0]
        api_keys = [
            segment.strip() for segment in api_key.split(",") if segment.strip()
        ]
        selected_api_key = api_keys[0] if api_keys else ""

        native_deployment = None
        if requested_transport == "native":
            from src.llm.native_transport import (
                build_draft_native_deployment,
                native_draft_block_reason,
            )

            native_block_reason = native_draft_block_reason(
                model=resolved_model, base_url=base_url
            )
            if native_block_reason is not None:
                # 原生传输明确拒绝接管：不留静默回退，标注保持 LiteLLM 的原因。
                return self._build_llm_channel_result(
                    success=False,
                    message=(
                        "Native transport does not cover this channel shape; "
                        "the channel keeps the LiteLLM path"
                    ),
                    error=native_block_reason,
                    stage="chat_completion",
                    error_code="unsupported_transport",
                    retryable=False,
                    details={
                        "transport": "native",
                        "reason": native_block_reason,
                        "model": resolved_model,
                    },
                    resolved_protocol=resolved_protocol or None,
                    resolved_model=resolved_model,
                    latency_ms=None,
                    capability_results=self._build_skipped_capability_results(
                        requested_capabilities,
                        "base_test_failed",
                        "Skipped because the base channel test did not pass",
                    ),
                )
            native_deployment = build_draft_native_deployment(
                model=resolved_model,
                base_url=base_url,
                api_key=selected_api_key,
            )

        call_kwargs: Dict[str, Any] = {
            "model": resolved_model,
            "messages": [{"role": "user", "content": "Reply with OK"}],
            "max_tokens": 256,  # Allow MiniMax-M3.1-Flash thinking plus response
            "timeout": max(5.0, float(timeout_seconds)),
        }
        if selected_api_key:
            call_kwargs["api_key"] = selected_api_key
        if base_url.strip():
            call_kwargs["api_base"] = base_url.strip()
        call_kwargs = apply_litellm_generation_params(
            call_kwargs,
            resolved_model,
            self._get_runtime_llm_temperature(),
        )
        call_kwargs = apply_minimax_reasoning_params(
            call_kwargs,
            [resolved_model],
            Config.get_instance().minimax_reasoning_effort,
        )

        try:
            import litellm
            from src.agent.llm_adapter import (
                resolve_fallback_litellm_wire_models,
                register_fallback_model_pricing,
            )

            # Register fallback pricing for OpenAI-compatible models to prevent cost calculation errors
            # NOTE: SystemConfigService does not define a ``_config`` attribute; this
            # branch is intentionally defensive and stays a no-op when absent.
            config_model_list = None
            _maybe_config = getattr(self, "_config", None)
            if _maybe_config is not None:
                config_model_list = getattr(_maybe_config, "llm_model_list", None)
            register_fallback_model_pricing(
                resolve_fallback_litellm_wire_models(
                    resolved_model,
                    config_model_list,
                )
            )

            started_at = time.perf_counter()
            response = call_litellm_with_param_recovery(
                lambda kwargs: self._dispatch_llm_channel_completion(
                    litellm_module=litellm,
                    call_kwargs=kwargs,
                    transport=requested_transport,
                    native_deployment=native_deployment,
                ),
                model=resolved_model,
                call_kwargs=call_kwargs,
                logger=logger,
                log_label="[LLM channel test]",
            )
            latency_ms = int((time.perf_counter() - started_at) * 1000)
            content, parse_error_code, parse_error, parse_reason = (
                self._extract_llm_completion_content(response)
            )
            if parse_error_code:
                message = (
                    "LLM channel returned an empty response"
                    if parse_error_code == "empty_response"
                    else "LLM channel returned an unexpected response format"
                )
                return self._build_llm_channel_result(
                    success=False,
                    message=message,
                    error=parse_error,
                    stage="response_parse",
                    error_code=parse_error_code,
                    retryable=False,
                    details={"response_error": parse_error, "reason": parse_reason},
                    resolved_protocol=resolved_protocol or None,
                    resolved_model=resolved_model,
                    latency_ms=latency_ms,
                    capability_results=self._build_skipped_capability_results(
                        requested_capabilities,
                        "base_test_failed",
                        "Skipped because the base channel test did not pass",
                    ),
                )

            capability_results = (
                self._run_llm_capability_checks(
                    litellm_module=litellm,
                    resolved_model=resolved_model,
                    selected_api_key=selected_api_key,
                    base_url=base_url,
                    timeout_seconds=timeout_seconds,
                    capability_checks=requested_capabilities,
                    transport=requested_transport,
                    native_deployment=native_deployment,
                )
                if requested_capabilities
                else {}
            )
            return self._build_llm_channel_result(
                success=True,
                message="LLM channel test succeeded",
                error=None,
                stage="chat_completion",
                error_code=None,
                retryable=False,
                details={
                    "response_preview": content[:80],
                    "transport": requested_transport,
                },
                resolved_protocol=resolved_protocol or None,
                resolved_model=resolved_model,
                latency_ms=latency_ms,
                capability_results=capability_results,
            )
        except Exception as exc:
            logger.warning("LLM channel test failed for %s: %s", channel_name, exc)
            diagnostic = self._classify_llm_exception(exc)
            return self._build_llm_channel_result(
                success=False,
                message=diagnostic.message,
                error=str(exc),
                stage="chat_completion",
                error_code=diagnostic.error_code,
                retryable=diagnostic.retryable,
                details=self._merge_llm_diagnostic_details(
                    {"model": resolved_model}, diagnostic
                ),
                resolved_protocol=resolved_protocol or None,
                resolved_model=resolved_model,
                latency_ms=None,
                capability_results=self._build_skipped_capability_results(
                    requested_capabilities,
                    "base_test_failed",
                    "Skipped because the base channel test did not pass",
                ),
            )

    @classmethod
    def _normalize_llm_capability_checks(
        cls, capability_checks: Sequence[str]
    ) -> List[str]:
        requested = {
            str(check).strip().lower()
            for check in capability_checks
            if str(check).strip()
        }
        return [check for check in cls._LLM_CAPABILITY_ORDER if check in requested]

    @classmethod
    def _build_skipped_capability_results(
        cls,
        capability_checks: Sequence[str],
        reason: str,
        message: str,
    ) -> Dict[str, Dict[str, Any]]:
        return {
            capability: cls._build_llm_capability_result(
                capability=capability,
                status="skipped",
                message=message,
                error_code="skipped",
                retryable=False,
                details={"reason": reason},
            )
            for capability in capability_checks
        }

    @staticmethod
    def _dispatch_llm_channel_completion(
        *,
        litellm_module: Any,
        call_kwargs: Dict[str, Any],
        transport: str = "litellm",
        native_deployment: Any = None,
    ) -> Any:
        """渠道测试（含能力探测）的统一传输分发：litellm 或原生边界。"""
        if transport == "native" and native_deployment is not None:
            from functools import partial

            from src.llm.concurrency import limited_completion
            from src.llm.native_transport import native_completion

            return limited_completion(
                partial(native_completion, native_deployment), **call_kwargs
            )
        from src.llm.concurrency import limited_completion

        return limited_completion(litellm_module.completion, **call_kwargs)

    @classmethod
    def _run_llm_capability_checks(
        cls,
        *,
        litellm_module: Any,
        resolved_model: str,
        selected_api_key: str,
        base_url: str,
        timeout_seconds: float,
        capability_checks: Sequence[str],
        transport: str = "litellm",
        native_deployment: Any = None,
    ) -> Dict[str, Dict[str, Any]]:
        results: Dict[str, Dict[str, Any]] = {}
        for capability in capability_checks:
            if capability == "json":
                results[capability] = cls._run_json_capability_check(
                    litellm_module=litellm_module,
                    resolved_model=resolved_model,
                    selected_api_key=selected_api_key,
                    base_url=base_url,
                    timeout_seconds=timeout_seconds,
                    transport=transport,
                    native_deployment=native_deployment,
                )
            elif capability == "tools":
                results[capability] = cls._run_tools_capability_check(
                    litellm_module=litellm_module,
                    resolved_model=resolved_model,
                    selected_api_key=selected_api_key,
                    base_url=base_url,
                    timeout_seconds=timeout_seconds,
                    transport=transport,
                    native_deployment=native_deployment,
                )
            elif capability == "stream":
                results[capability] = cls._run_stream_capability_check(
                    litellm_module=litellm_module,
                    resolved_model=resolved_model,
                    selected_api_key=selected_api_key,
                    base_url=base_url,
                    timeout_seconds=timeout_seconds,
                    transport=transport,
                    native_deployment=native_deployment,
                )
            elif capability == "vision":
                results[capability] = cls._run_vision_capability_check(
                    litellm_module=litellm_module,
                    resolved_model=resolved_model,
                    selected_api_key=selected_api_key,
                    base_url=base_url,
                    timeout_seconds=timeout_seconds,
                    transport=transport,
                    native_deployment=native_deployment,
                )
        return results

    @classmethod
    def _run_json_capability_check(
        cls,
        *,
        litellm_module: Any,
        resolved_model: str,
        selected_api_key: str,
        base_url: str,
        timeout_seconds: float,
        transport: str = "litellm",
        native_deployment: Any = None,
    ) -> Dict[str, Any]:
        try:
            started_at = time.perf_counter()
            response = cls._dispatch_llm_channel_completion(
                litellm_module=litellm_module,
                call_kwargs=cls._build_llm_capability_completion_kwargs(
                    resolved_model=resolved_model,
                    selected_api_key=selected_api_key,
                    base_url=base_url,
                    timeout_seconds=timeout_seconds,
                    messages=[
                        {
                            "role": "user",
                            "content": 'Return exactly this JSON object: {"status":"ok"}',
                        }
                    ],
                    max_tokens=64,
                    extra={"response_format": {"type": "json_object"}},
                ),
                transport=transport,
                native_deployment=native_deployment,
            )
            latency_ms = int((time.perf_counter() - started_at) * 1000)
            content, parse_error_code, parse_error, parse_reason = (
                cls._extract_llm_completion_content(response)
            )
            if parse_error_code:
                return cls._build_llm_capability_result(
                    capability="json",
                    status="failed",
                    message="JSON capability check returned no parseable content",
                    error_code=parse_error_code,
                    retryable=False,
                    latency_ms=latency_ms,
                    details={"reason": parse_reason, "response_error": parse_error},
                )
            try:
                payload = json.loads(content)
            except ValueError:
                return cls._build_llm_capability_result(
                    capability="json",
                    status="failed",
                    message="JSON capability check returned non-JSON content",
                    error_code="format_error",
                    retryable=False,
                    latency_ms=latency_ms,
                    details={"reason": "non_json", "response_preview": content[:80]},
                )
            if not isinstance(payload, dict) or payload.get("status") != "ok":
                return cls._build_llm_capability_result(
                    capability="json",
                    status="failed",
                    message="JSON capability check returned unexpected JSON",
                    error_code="format_error",
                    retryable=False,
                    latency_ms=latency_ms,
                    details={"reason": "non_json", "response_preview": content[:80]},
                )
            return cls._build_llm_capability_result(
                capability="json",
                status="passed",
                message="JSON output capability check passed",
                latency_ms=latency_ms,
                details={"reason": "json_valid"},
            )
        except Exception as exc:
            diagnostic = cls._classify_llm_capability_exception(exc, "json")
            return cls._build_llm_capability_result_from_diagnostic(
                "json", diagnostic, str(exc)
            )

    @classmethod
    def _run_tools_capability_check(
        cls,
        *,
        litellm_module: Any,
        resolved_model: str,
        selected_api_key: str,
        base_url: str,
        timeout_seconds: float,
        transport: str = "litellm",
        native_deployment: Any = None,
    ) -> Dict[str, Any]:
        tools = [
            {
                "type": "function",
                "function": {
                    "name": "dsa_probe_echo",
                    "description": "Return the provided text.",
                    "parameters": {
                        "type": "object",
                        "properties": {"text": {"type": "string"}},
                        "required": ["text"],
                    },
                },
            }
        ]
        try:
            started_at = time.perf_counter()
            response = cls._dispatch_llm_channel_completion(
                litellm_module=litellm_module,
                call_kwargs=cls._build_llm_capability_completion_kwargs(
                    resolved_model=resolved_model,
                    selected_api_key=selected_api_key,
                    base_url=base_url,
                    timeout_seconds=timeout_seconds,
                    messages=[
                        {
                            "role": "user",
                            "content": "Call the dsa_probe_echo tool with text set to ok.",
                        }
                    ],
                    max_tokens=64,
                    extra={
                        "tools": tools,
                        "tool_choice": {
                            "type": "function",
                            "function": {"name": "dsa_probe_echo"},
                        },
                    },
                ),
                transport=transport,
                native_deployment=native_deployment,
            )
            latency_ms = int((time.perf_counter() - started_at) * 1000)
            tool_names = cls._extract_llm_tool_call_names(response)
            if "dsa_probe_echo" not in tool_names:
                return cls._build_llm_capability_result(
                    capability="tools",
                    status="failed",
                    message="Tool calling capability check did not return the probe tool call",
                    error_code="capability_unsupported",
                    retryable=False,
                    latency_ms=latency_ms,
                    details={"reason": "tool_calls_missing", "tool_calls": tool_names},
                )
            return cls._build_llm_capability_result(
                capability="tools",
                status="passed",
                message="Tool calling capability check passed",
                latency_ms=latency_ms,
                details={"reason": "tool_call_returned"},
            )
        except Exception as exc:
            diagnostic = cls._classify_llm_capability_exception(exc, "tools")
            return cls._build_llm_capability_result_from_diagnostic(
                "tools", diagnostic, str(exc)
            )

    @classmethod
    def _run_stream_capability_check(
        cls,
        *,
        litellm_module: Any,
        resolved_model: str,
        selected_api_key: str,
        base_url: str,
        timeout_seconds: float,
        transport: str = "litellm",
        native_deployment: Any = None,
    ) -> Dict[str, Any]:
        stream = None
        started_at = time.perf_counter()
        try:
            stream = cls._dispatch_llm_channel_completion(
                litellm_module=litellm_module,
                call_kwargs=cls._build_llm_capability_completion_kwargs(
                    resolved_model=resolved_model,
                    selected_api_key=selected_api_key,
                    base_url=base_url,
                    timeout_seconds=timeout_seconds,
                    messages=[{"role": "user", "content": "Reply with OK"}],
                    max_tokens=32,
                    extra={"stream": True},
                ),
                transport=transport,
                native_deployment=native_deployment,
            )
            for index, chunk in enumerate(stream):
                content = cls._extract_llm_stream_chunk_content(chunk)
                if content:
                    latency_ms = int((time.perf_counter() - started_at) * 1000)
                    return cls._build_llm_capability_result(
                        capability="stream",
                        status="passed",
                        message="Streaming capability check passed",
                        latency_ms=latency_ms,
                        details={"reason": "stream_chunk_received"},
                    )
                if index + 1 >= cls._LLM_STREAM_CHUNK_LIMIT:
                    break
            latency_ms = int((time.perf_counter() - started_at) * 1000)
            return cls._build_llm_capability_result(
                capability="stream",
                status="failed",
                message="Streaming capability check returned no content chunks",
                error_code="empty_response",
                retryable=False,
                latency_ms=latency_ms,
                details={"reason": "stream_no_content"},
            )
        except Exception as exc:
            diagnostic = cls._classify_llm_capability_exception(exc, "stream")
            return cls._build_llm_capability_result_from_diagnostic(
                "stream", diagnostic, str(exc)
            )
        finally:
            close_stream = getattr(stream, "close", None)
            if callable(close_stream):
                try:
                    close_stream()
                except Exception as exc:
                    logger.debug("Failed to close LLM stream capability probe: %s", exc)

    @classmethod
    def _run_vision_capability_check(
        cls,
        *,
        litellm_module: Any,
        resolved_model: str,
        selected_api_key: str,
        base_url: str,
        timeout_seconds: float,
        transport: str = "litellm",
        native_deployment: Any = None,
    ) -> Dict[str, Any]:
        try:
            started_at = time.perf_counter()
            response = cls._dispatch_llm_channel_completion(
                litellm_module=litellm_module,
                call_kwargs=cls._build_llm_capability_completion_kwargs(
                    resolved_model=resolved_model,
                    selected_api_key=selected_api_key,
                    base_url=base_url,
                    timeout_seconds=timeout_seconds,
                    messages=[
                        {
                            "role": "user",
                            "content": [
                                {
                                    "type": "text",
                                    "text": "Reply with OK if this image is visible.",
                                },
                                {
                                    "type": "image_url",
                                    "image_url": {
                                        "url": cls._LLM_CAPABILITY_PROBE_IMAGE
                                    },
                                },
                            ],
                        }
                    ],
                    max_tokens=32,
                ),
                transport=transport,
                native_deployment=native_deployment,
            )
            latency_ms = int((time.perf_counter() - started_at) * 1000)
            content, parse_error_code, parse_error, parse_reason = (
                cls._extract_llm_completion_content(response)
            )
            if parse_error_code:
                return cls._build_llm_capability_result(
                    capability="vision",
                    status="failed",
                    message="Vision capability check returned no parseable content",
                    error_code=parse_error_code,
                    retryable=False,
                    latency_ms=latency_ms,
                    details={"reason": parse_reason, "response_error": parse_error},
                )
            return cls._build_llm_capability_result(
                capability="vision",
                status="passed",
                message="Vision capability check passed",
                latency_ms=latency_ms,
                details={
                    "reason": "vision_response_received",
                    "response_preview": content[:80],
                },
            )
        except Exception as exc:
            diagnostic = cls._classify_llm_capability_exception(exc, "vision")
            return cls._build_llm_capability_result_from_diagnostic(
                "vision", diagnostic, str(exc)
            )

    @classmethod
    def _build_llm_capability_completion_kwargs(
        cls,
        *,
        resolved_model: str,
        selected_api_key: str,
        base_url: str,
        timeout_seconds: float,
        messages: List[Dict[str, Any]],
        max_tokens: int,
        extra: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        try:
            timeout = float(timeout_seconds)
        except (TypeError, ValueError):
            timeout = 10.0
        call_kwargs: Dict[str, Any] = {
            "model": resolved_model,
            "messages": messages,
            "max_tokens": max_tokens,
            "timeout": min(max(5.0, timeout), 10.0),
        }
        if selected_api_key:
            call_kwargs["api_key"] = selected_api_key
        if base_url.strip():
            call_kwargs["api_base"] = base_url.strip()
        if extra:
            call_kwargs.update(extra)
        call_kwargs = apply_litellm_generation_params(
            call_kwargs,
            resolved_model,
            0.0,
        )
        call_kwargs = apply_minimax_reasoning_params(
            call_kwargs,
            [resolved_model],
            Config.get_instance().minimax_reasoning_effort,
        )
        return call_kwargs

    @classmethod
    def _build_llm_capability_result(
        cls,
        *,
        capability: str,
        status: str,
        message: str,
        error_code: Optional[str] = None,
        retryable: bool = False,
        latency_ms: Optional[int] = None,
        details: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        return {
            "status": status,
            "message": cls._sanitize_llm_error_text(message),
            "error_code": error_code,
            "stage": f"capability_{capability}",
            "retryable": retryable,
            "latency_ms": latency_ms,
            "details": cls._sanitize_llm_details(
                {"capability": capability, **(details or {})}
            ),
        }

    @classmethod
    def _build_llm_capability_result_from_diagnostic(
        cls,
        capability: str,
        diagnostic: _LLMDiagnostic,
        error: str,
    ) -> Dict[str, Any]:
        details = cls._merge_llm_diagnostic_details({"error": error}, diagnostic)
        return cls._build_llm_capability_result(
            capability=capability,
            status="failed",
            message=diagnostic.message,
            error_code=diagnostic.error_code,
            retryable=diagnostic.retryable,
            details=details,
        )

    @staticmethod
    def _extract_llm_tool_call_names(response: Any) -> List[str]:
        choices = (
            response.get("choices")
            if isinstance(response, dict)
            else getattr(response, "choices", None)
        )
        if not choices:
            return []
        choice = choices[0]
        message = (
            choice.get("message")
            if isinstance(choice, dict)
            else getattr(choice, "message", None)
        )
        if isinstance(message, dict):
            tool_calls = message.get("tool_calls")
        else:
            tool_calls = (
                getattr(message, "tool_calls", None) if message is not None else None
            )
        names: List[str] = []
        for call in tool_calls or []:
            function = (
                call.get("function")
                if isinstance(call, dict)
                else getattr(call, "function", None)
            )
            if isinstance(function, dict):
                name = str(function.get("name") or "").strip()
            else:
                name = str(getattr(function, "name", "") or "").strip()
            if name:
                names.append(name)
        return names

    @staticmethod
    def _extract_llm_stream_chunk_content(chunk: Any) -> str:
        choices = (
            chunk.get("choices")
            if isinstance(chunk, dict)
            else getattr(chunk, "choices", None)
        )
        if not choices:
            return ""
        choice = choices[0]
        delta = (
            choice.get("delta")
            if isinstance(choice, dict)
            else getattr(choice, "delta", None)
        )
        message = (
            choice.get("message")
            if isinstance(choice, dict)
            else getattr(choice, "message", None)
        )
        for container in (delta, message):
            if not container:
                continue
            content = (
                container.get("content")
                if isinstance(container, dict)
                else getattr(container, "content", None)
            )
            if content:
                return str(content)
        content = (
            choice.get("text")
            if isinstance(choice, dict)
            else getattr(choice, "text", None)
        )
        return str(content or "")

    @classmethod
    def _classify_llm_capability_exception(
        cls, exc: Exception, capability: str
    ) -> _LLMDiagnostic:
        text = str(exc).lower()
        capability_tokens = {
            "json": ("response_format", "json_object", "json mode"),
            "tools": ("tool_choice", "tools", "function calling", "tool call"),
            "stream": ("stream", "streaming"),
            "vision": ("image", "image_url", "vision", "multimodal", "multi-modal"),
        }
        unsupported_markers = (
            "unsupported",
            "not support",
            "not supported",
            "unknown parameter",
            "unrecognized parameter",
            "invalid parameter",
            "unexpected keyword",
            "not allowed",
        )
        has_unsupported_marker = any(marker in text for marker in unsupported_markers)
        has_capability_token = any(
            token in text for token in capability_tokens.get(capability, ())
        )
        if has_unsupported_marker and (has_capability_token or capability in text):
            return _LLMDiagnostic(
                "capability_unsupported",
                False,
                f"LLM channel does not support {capability} capability",
                "capability_unsupported",
                {"capability": capability},
            )
        return cls._classify_llm_exception(exc)

    def update(
        self,
        config_version: str,
        items: Sequence[Dict[str, str]],
        mask_token: str = "******",
        reload_now: bool = True,
    ) -> Dict[str, Any]:
        """Validate and persist updates into `.env`, then reload runtime config."""
        current_version = self._manager.get_config_version()
        if current_version != config_version:
            raise ConfigConflictError(current_version=current_version)

        issues = self._collect_issues(items=items, mask_token=mask_token)
        errors = [issue for issue in issues if issue["severity"] == "error"]
        if errors:
            raise ConfigValidationError(issues=errors)

        previous_map = self._manager.read_config_map()
        from src.core.market_policy import require_stock_market
        from data_provider.base import canonical_stock_code
        existing_codes = {canonical_stock_code(code) for code in self._split_csv(previous_map.get("STOCK_LIST") or "")}
        for item in items:
            if item["key"].upper() == "STOCK_LIST":
                for code in self._split_csv(item["value"]):
                    if canonical_stock_code(code) not in existing_codes:
                        require_stock_market(code)
        submitted_keys: Set[str] = set()
        updates: List[Tuple[str, str]] = []
        sensitive_keys: Set[str] = set()
        for item in items:
            key = item["key"].upper()
            value = item["value"]
            field_schema = get_field_definition(key, value)
            normalized_value = self._normalize_value_for_storage(value, field_schema)
            submitted_keys.add(key)
            updates.append((key, normalized_value))
            if bool(field_schema.get("is_sensitive", False)):
                sensitive_keys.add(key)

        updated_keys, skipped_masked_keys, new_version = self._manager.apply_updates(
            updates=updates,
            sensitive_keys=sensitive_keys,
            mask_token=mask_token,
            expected_version=config_version,
        )

        warnings: List[str] = []
        reload_triggered = False
        if reload_now:
            try:
                Config.reset_instance()
                self._reload_runtime_singletons()
                setup_env(override=True)
                config = Config.get_instance()
                warnings.extend(config.validate())
                reload_triggered = True
            except Exception as exc:  # pragma: no cover - defensive branch
                logger.error("Configuration reload failed: %s", exc, exc_info=True)
                warnings.append("Configuration updated but reload failed")

        warnings.extend(
            self._build_explainability_warnings(
                submitted_keys=submitted_keys,
                reload_now=reload_now,
            )
        )
        warnings.extend(
            self._build_runtime_model_cleanup_warnings(
                previous_map=previous_map,
                updates=dict(updates),
            )
        )

        return {
            "success": True,
            "config_version": new_version,
            "applied_count": len(updated_keys),
            "skipped_masked_count": len(skipped_masked_keys),
            "reload_triggered": reload_triggered,
            "updated_keys": updated_keys,
            "warnings": warnings,
        }

    def mutate_stock_list(
        self,
        *,
        add: Sequence[str] = (),
        remove: Sequence[str] = (),
        max_attempts: int = 4,
    ) -> StockListMutation:
        """对 STOCK_LIST 做幂等合并突变（自选编辑与选股晋升共用入口）。

        基准列表取与设置 GET 相同的 effective 值解析：显式保存值优先
        （含显式保存的空列表覆盖运行时），``STOCK_LIST`` 未持久化时回退
        Docker 进程环境注入的运行时值（``_build_runtime_display_config_map``
        与 ``get_config`` 共用同一合并语义）。代码列表与 config_version
        绑定同一次 ``read_snapshot`` 快照，写入经 ``ConfigManager
        .apply_updates`` 的锁内 CAS。版本冲突时以最新快照重读合并重试
        ——与 settings 编辑或其他写入并发时，两个被接受的编辑都保留；
        重试上限内仍冲突则抛出 ConfigConflictError，不静默丢弃任何一侧。
        新增/删除均无变化时不触发写入与重载。
        """
        last_conflict: Optional[ConfigConflictError] = None
        for _attempt in range(max(1, max_attempts)):
            # 一致快照：列表与版本同一次锁内读取，settings 写入无法让本
            # 突变配对「旧列表 + 新版本」绕过 CAS。列表用与 get_config
            # 相同的 effective 合并（saved-first + runtime fallback），
            # 避免只读 .env 的突变把运行时注入的列表整体替换掉。
            current_map, _saved_map, config_version, _updated_at = (
                self._read_effective_config_snapshot()
            )
            current = self._split_csv(current_map.get("STOCK_LIST", ""))
            keys: Dict[str, int] = {}
            for index, code in enumerate(current):
                keys.setdefault(watchlist_match_key(code), index)

            added: List[str] = []
            duplicates: List[str] = []
            removed: List[str] = []
            not_present: List[str] = []
            for code in add:
                key = watchlist_match_key(code)
                if key in keys:
                    duplicates.append(code)
                    continue
                current.append(code)
                keys[key] = len(current) - 1
                added.append(code)
            for code in remove:
                key = watchlist_match_key(code)
                if key not in keys:
                    not_present.append(code)
                    continue
                del current[keys[key]]
                removed.append(code)
                keys = {watchlist_match_key(c): i for i, c in enumerate(current)}

            if not added and not removed:
                return StockListMutation(
                    final_codes=current,
                    duplicates=tuple(duplicates),
                    not_present=tuple(not_present),
                )
            try:
                self.update(
                    config_version=config_version,
                    items=[{"key": "STOCK_LIST", "value": ",".join(current)}],
                    mask_token="******",
                    reload_now=True,
                )
            except ConfigConflictError as exc:
                last_conflict = exc
                continue
            return StockListMutation(
                final_codes=current,
                added=tuple(added),
                duplicates=tuple(duplicates),
                removed=tuple(removed),
                not_present=tuple(not_present),
            )
        assert last_conflict is not None
        raise last_conflict

    def _build_explainability_warnings(
        self,
        *,
        submitted_keys: Set[str],
        reload_now: bool,
    ) -> List[str]:
        """Append user-facing runtime explainability warnings for key settings."""
        warnings: List[str] = []
        if not submitted_keys:
            return warnings

        current_map = self._manager.read_config_map()

        if submitted_keys & {"NEWS_MAX_AGE_DAYS", "NEWS_STRATEGY_PROFILE"}:
            raw_profile = current_map.get("NEWS_STRATEGY_PROFILE", "short")
            profile = normalize_news_strategy_profile(raw_profile)
            try:
                max_age = max(1, int(current_map.get("NEWS_MAX_AGE_DAYS", "3") or "3"))
            except (TypeError, ValueError):
                max_age = 3
            effective_days = resolve_news_window_days(
                news_max_age_days=max_age,
                news_strategy_profile=profile,
            )
            warnings.append(
                (
                    "新闻窗口已按策略计算："
                    f"NEWS_STRATEGY_PROFILE={profile}, "
                    f"NEWS_MAX_AGE_DAYS={max_age}, "
                    f"effective_days={effective_days} "
                    "(effective_days=min(profile_days, NEWS_MAX_AGE_DAYS))."
                )
            )

        if "MAX_WORKERS" in submitted_keys:
            try:
                max_workers = max(1, int(current_map.get("MAX_WORKERS", "3") or "3"))
            except (TypeError, ValueError):
                max_workers = 3
            if reload_now:
                warnings.append(
                    (
                        f"MAX_WORKERS={max_workers} 已保存。任务队列空闲时会自动应用；"
                        "若当前存在运行中任务，将在队列空闲后生效。"
                    )
                )
            else:
                warnings.append(
                    (
                        f"MAX_WORKERS={max_workers} 已写入 .env，但本次未触发运行时重载"
                        "（reload_now=false）；重载后才会应用。"
                    )
                )

        startup_only_run_keys = submitted_keys & {
            "RUN_IMMEDIATELY",
        }
        if startup_only_run_keys:
            warnings.append(
                (
                    f"{', '.join(sorted(startup_only_run_keys))} 已写入 .env。"
                    "它属于启动期单次运行配置：当前已运行的 WebUI/API 进程不会因为本次保存立即触发分析；"
                    "请重启当前进程后，在非 schedule 模式下按新值生效。"
                )
            )

        startup_only_schedule_keys = submitted_keys & {
            "SCHEDULE_ENABLED",
            "SCHEDULE_RUN_IMMEDIATELY",
        }
        if startup_only_schedule_keys:
            warnings.append(
                (
                    f"{', '.join(sorted(startup_only_schedule_keys))} 已写入 .env。"
                    "这些属于启动期调度模式配置：当前已运行的 WebUI/API 进程不会因为本次保存启动、"
                    "停止或重建 scheduler；请重启当前进程，并以 schedule 模式重新启动后生效。"
                )
            )

        if "SCHEDULE_TIME" in submitted_keys:
            schedule_time = (
                current_map.get("SCHEDULE_TIME", "") or ""
            ).strip() or "18:00"
            warnings.append(
                (
                    f"SCHEDULE_TIME={schedule_time} 已写入 .env。"
                    "如果当前进程已经以 schedule 模式运行，scheduler 会在下一轮检查中自动重建 daily job；"
                    "如果当前进程未以 schedule 模式运行，本次保存不会启动 scheduler。"
                )
            )

        startup_only_bind_keys = submitted_keys & {
            "WEBUI_HOST",
            "WEBUI_PORT",
        }
        if startup_only_bind_keys:
            warnings.append(
                (
                    f"{', '.join(sorted(startup_only_bind_keys))} 已写入 .env。"
                    "这些属于启动期监听配置：当前已运行的 WebUI/API 进程不会因为本次保存重新绑定监听地址或端口；"
                    "请重启当前进程、Docker 容器或服务管理器后生效。"
                )
            )

        return warnings

    @staticmethod
    def _build_runtime_model_cleanup_warnings(
        *,
        previous_map: Dict[str, str],
        updates: Dict[str, str],
    ) -> List[str]:
        """Explain when save payload clears stale runtime model references."""
        runtime_labels = {
            "LITELLM_MODEL": "主模型",
            "AGENT_LITELLM_MODEL": "Agent 主模型",
            "VISION_MODEL": "Vision 模型",
        }
        cleared_labels: List[str] = []
        for key, label in runtime_labels.items():
            if (
                previous_map.get(key, "").strip()
                and key in updates
                and not updates[key].strip()
            ):
                cleared_labels.append(label)

        removed_fallbacks: List[str] = []
        if "LITELLM_FALLBACK_MODELS" in updates:
            previous_fallbacks = [
                item.strip()
                for item in previous_map.get("LITELLM_FALLBACK_MODELS", "").split(",")
                if item.strip()
            ]
            next_fallbacks = {
                item.strip()
                for item in updates["LITELLM_FALLBACK_MODELS"].split(",")
                if item.strip()
            }
            removed_fallbacks = [
                item for item in previous_fallbacks if item not in next_fallbacks
            ]

        if not cleared_labels and not removed_fallbacks:
            return []

        cleaned_targets = list(cleared_labels)
        if removed_fallbacks:
            cleaned_targets.append("备选模型中的失效项")

        cleaned_text = " / ".join(cleaned_targets)
        warning = (
            f"检测到已同步清理失效的运行时模型引用：{cleaned_text}。"
            "如需恢复，请先补回对应渠道模型列表后重新选择；"
            "也可用桌面端导出备份或手动 .env 还原之前的 LLM_* / "
            "LITELLM_MODEL / AGENT_LITELLM_MODEL / VISION_MODEL / LLM_TEMPERATURE。"
        )
        return [warning]

    def apply_simple_updates(
        self,
        updates: Sequence[Tuple[str, str]],
        mask_token: str = "******",
    ) -> None:
        """Apply raw key updates without validation (internal service use only)."""
        self._manager.apply_updates(
            updates=updates,
            sensitive_keys=set(),
            mask_token=mask_token,
        )

    @staticmethod
    def _parse_imported_env_content(content: str) -> List[Dict[str, str]]:
        """Parse raw `.env` text into update items using current dotenv semantics."""
        normalized_content = content.replace("\ufeff", "")
        if not normalized_content.strip():
            raise ConfigImportError("未识别到有效 .env 配置")

        from dotenv import dotenv_values

        parsed = dotenv_values(stream=io.StringIO(normalized_content))
        updates: List[Dict[str, str]] = []
        for key, value in parsed.items():
            if key is None:
                continue
            updates.append(
                {
                    "key": str(key).upper(),
                    "value": "" if value is None else str(value),
                }
            )

        if not updates:
            raise ConfigImportError("未识别到有效 .env 配置")

        return updates

    def _collect_issues(
        self, items: Sequence[Dict[str, str]], mask_token: str
    ) -> List[Dict[str, Any]]:
        """Collect field-level and cross-field validation issues."""
        saved_config_map = self._manager.read_config_map()
        display_config_map = self._build_display_config_map(saved_config_map)
        runtime_config_map = self._build_runtime_display_config_map(display_config_map)
        effective_map = {
            **runtime_config_map,
            **display_config_map,
        }
        issues: List[Dict[str, Any]] = []
        updated_map: Dict[str, str] = {}

        for item in items:
            key = item["key"].upper()
            value = item["value"]
            field_schema = get_field_definition(key, value)
            is_sensitive = bool(field_schema.get("is_sensitive", False))

            if is_sensitive and value == mask_token and saved_config_map.get(key):
                continue

            updated_map[key] = value
            effective_map[key] = value
            issues.extend(
                self._validate_value(key=key, value=value, field_schema=field_schema)
            )

        issues.extend(
            self._validate_cross_field(
                effective_map=effective_map, updated_keys=set(updated_map.keys())
            )
        )
        return issues

    @staticmethod
    def _validate_value(
        key: str, value: str, field_schema: Dict[str, Any]
    ) -> List[Dict[str, Any]]:
        """Validate a single field value against schema metadata."""
        issues: List[Dict[str, Any]] = []
        data_type = field_schema.get("data_type", "string")
        validation = field_schema.get("validation", {}) or {}
        is_required = field_schema.get("is_required", False)

        # Empty values are valid for non-required fields (skip type validation)
        if not value.strip() and not is_required:
            return issues

        if ("\n" in value or "\r" in value) and data_type != "json":
            issues.append(
                {
                    "key": key,
                    "code": "invalid_value",
                    "message": "Value cannot contain newline characters",
                    "severity": "error",
                    "expected": "single-line value",
                    "actual": "contains newline",
                }
            )
            return issues

        if data_type == "integer":
            try:
                numeric: float = int(value)
            except ValueError:
                return [
                    {
                        "key": key,
                        "code": "invalid_type",
                        "message": "Value must be an integer",
                        "severity": "error",
                        "expected": "integer",
                        "actual": value,
                    }
                ]
            issues.extend(
                SystemConfigService._validate_numeric_range(key, numeric, validation)
            )

        elif data_type == "number":
            try:
                numeric = float(value)
            except ValueError:
                return [
                    {
                        "key": key,
                        "code": "invalid_type",
                        "message": "Value must be a number",
                        "severity": "error",
                        "expected": "number",
                        "actual": value,
                    }
                ]
            issues.extend(
                SystemConfigService._validate_numeric_range(key, numeric, validation)
            )

        elif data_type == "boolean":
            if value.strip().lower() not in {"true", "false"}:
                issues.append(
                    {
                        "key": key,
                        "code": "invalid_type",
                        "message": "Value must be true or false",
                        "severity": "error",
                        "expected": "true|false",
                        "actual": value,
                    }
                )

        elif data_type == "time":
            pattern = validation.get("pattern") or r"^([01]\d|2[0-3]):[0-5]\d$"
            if not re.match(pattern, value.strip()):
                issues.append(
                    {
                        "key": key,
                        "code": "invalid_format",
                        "message": "Value must be in HH:MM format",
                        "severity": "error",
                        "expected": "HH:MM",
                        "actual": value,
                    }
                )

        elif data_type == "json":
            try:
                parsed = json.loads(value)
            except json.JSONDecodeError:
                issues.append(
                    {
                        "key": key,
                        "code": "invalid_json",
                        "message": "Value must be valid JSON",
                        "severity": "error",
                        "expected": "valid JSON",
                        "actual": value[:120],
                    }
                )
            else:
                if key == "AGENT_EVENT_ALERT_RULES_JSON":
                    try:
                        from src.agent.events import (
                            parse_event_alert_rules,
                            validate_event_alert_rule,
                        )

                        rule_index: int | None = 0
                        for rule_index, rule in enumerate(
                            parse_event_alert_rules(parsed), start=1
                        ):
                            validate_event_alert_rule(rule)
                    except ValueError as exc:
                        issues.append(
                            {
                                "key": key,
                                "code": "invalid_event_rule",
                                "message": f"Rule validation failed: {exc}",
                                "severity": "error",
                                "expected": "supported EventMonitor rule fields and enum values",
                                "actual": f"rule #{locals().get('rule_index', 0) or 1}",
                            }
                        )

        elif validation.get("pattern"):
            pattern = validation["pattern"]
            if not re.match(pattern, value.strip()):
                issues.append(
                    {
                        "key": key,
                        "code": "invalid_format",
                        "message": "Value does not match the required format",
                        "severity": "error",
                        "expected": pattern,
                        "actual": value,
                    }
                )

        if validation.get("timezone") and value:
            try:
                validate_notification_timezone(value)
            except ValueError as exc:
                issues.append(
                    {
                        "key": key,
                        "code": "invalid_timezone",
                        "message": str(exc),
                        "severity": "error",
                        "expected": "valid IANA timezone or empty",
                        "actual": value,
                    }
                )

        if "enum" in validation and value and value not in validation["enum"]:
            issues.append(
                {
                    "key": key,
                    "code": "invalid_enum",
                    "message": "Value is not in allowed options",
                    "severity": "error",
                    "expected": ",".join(validation["enum"]),
                    "actual": value,
                }
            )

        if "allowed_values" in validation and value:
            delimiter = validation.get("delimiter")
            raw_values = value.split(delimiter) if delimiter else [value]
            allowed_values = {
                str(item).strip().lower() for item in validation["allowed_values"]
            }
            invalid_values = []
            seen_invalid = set()
            for raw_item in raw_values:
                item = raw_item.strip().lower()
                if not item:
                    continue
                if item not in allowed_values and item not in seen_invalid:
                    invalid_values.append(item)
                    seen_invalid.add(item)
            if invalid_values:
                issues.append(
                    {
                        "key": key,
                        "code": "invalid_allowed_value",
                        "message": "Value contains unsupported item(s)",
                        "severity": "error",
                        "expected": ",".join(
                            str(item) for item in validation["allowed_values"]
                        ),
                        "actual": ", ".join(invalid_values),
                    }
                )

        if validation.get("item_type") == "url":
            delimiter = validation.get("delimiter", ",")
            values = (
                [item.strip() for item in value.split(delimiter)]
                if validation.get("multi_value")
                else [value.strip()]
            )
            allowed_schemes = tuple(
                validation.get("allowed_schemes", ["http", "https"])
            )
            invalid_values = [
                item
                for item in values
                if item
                and not SystemConfigService._is_valid_url(
                    item, allowed_schemes=allowed_schemes
                )
            ]
            if invalid_values:
                issues.append(
                    {
                        "key": key,
                        "code": "invalid_url",
                        "message": "Value must contain valid URLs with scheme and host",
                        "severity": "error",
                        "expected": ",".join(allowed_schemes) + " URL(s)",
                        "actual": ", ".join(invalid_values[:3]),
                    }
                )

        if key == "NTFY_URL" and value.strip():
            allowed_schemes = tuple(
                validation.get("allowed_schemes", ["http", "https"])
            )
            if SystemConfigService._is_valid_url(
                value.strip(), allowed_schemes=allowed_schemes
            ):
                ntfy_server_url, ntfy_topic = resolve_ntfy_endpoint(value)
                if not ntfy_server_url or not ntfy_topic:
                    issues.append(
                        {
                            "key": key,
                            "code": "invalid_ntfy_url",
                            "message": "NTFY_URL must include a topic path, e.g. https://ntfy.sh/my-topic",
                            "severity": "error",
                            "expected": "ntfy publish endpoint with topic path",
                            "actual": value,
                        }
                    )

        if key == "GOTIFY_URL" and value.strip():
            allowed_schemes = tuple(
                validation.get("allowed_schemes", ["http", "https"])
            )
            if SystemConfigService._is_valid_url(
                value.strip(), allowed_schemes=allowed_schemes
            ):
                gotify_endpoint = resolve_gotify_message_endpoint(value)
                if not gotify_endpoint:
                    issues.append(
                        {
                            "key": key,
                            "code": "invalid_gotify_url",
                            "message": "GOTIFY_URL must be a Gotify server base URL and must not include /message",
                            "severity": "error",
                            "expected": "Gotify server base URL, e.g. https://gotify.example",
                            "actual": value,
                        }
                    )

        return issues

    @staticmethod
    def _normalize_value_for_storage(value: str, field_schema: Dict[str, Any]) -> str:
        """Normalize submitted values before persisting to the single-line .env file."""
        if field_schema.get("data_type", "string") != "json":
            return value

        if not value.strip():
            return value

        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            return value

        return json.dumps(parsed, ensure_ascii=False, separators=(",", ":"))

    @staticmethod
    def _validate_numeric_range(
        key: str, numeric_value: float, validation: Dict[str, Any]
    ) -> List[Dict[str, Any]]:
        issues: List[Dict[str, Any]] = []
        min_value = validation.get("min")
        max_value = validation.get("max")

        if min_value is not None and numeric_value < min_value:
            issues.append(
                {
                    "key": key,
                    "code": "out_of_range",
                    "message": "Value is lower than minimum",
                    "severity": "error",
                    "expected": f">={min_value}",
                    "actual": str(numeric_value),
                }
            )
        if max_value is not None and numeric_value > max_value:
            issues.append(
                {
                    "key": key,
                    "code": "out_of_range",
                    "message": "Value is greater than maximum",
                    "severity": "error",
                    "expected": f"<={max_value}",
                    "actual": str(numeric_value),
                }
            )
        return issues

    @staticmethod
    def _is_valid_url(value: str, allowed_schemes: Tuple[str, ...]) -> bool:
        """Return True when *value* looks like a valid absolute URL."""
        parsed = urlparse(value)
        return parsed.scheme in allowed_schemes and bool(parsed.netloc)

    @staticmethod
    def _canonical_ipv4_numeric_host(host: str) -> Optional[str]:
        """Return canonical IPv4 for libc-style numeric host aliases."""
        import socket

        candidate = (host or "").lower()
        if not candidate or ":" in candidate:
            return None

        try:
            return socket.inet_ntoa(socket.inet_aton(candidate))
        except (OSError, ValueError):
            return None

    @staticmethod
    def _is_noncanonical_ipv4_numeric_host(host: str) -> bool:
        canonical = SystemConfigService._canonical_ipv4_numeric_host(host)
        return canonical is not None and host.lower() != canonical

    @staticmethod
    def _normalize_hostname_for_security(host: str) -> Optional[str]:
        """Return a normalized ASCII host for URL safety checks."""
        import unicodedata

        candidate = (host or "").strip().lower().rstrip(".")
        if not candidate:
            return None
        if ":" in candidate:
            return candidate
        try:
            normalized = unicodedata.normalize("NFKC", candidate)
            ascii_host = normalized.encode("idna").decode("ascii").lower().rstrip(".")
        except UnicodeError:
            return None
        return ascii_host or None

    @staticmethod
    def _is_valid_llm_base_url(
        value: str, allowed_schemes: Tuple[str, ...] = ("http", "https")
    ) -> bool:
        """Return True when an LLM base URL is safe to parse consistently."""
        if not value:
            return False
        if any(
            char == "\\" or char.isspace() or ord(char) < 32 or ord(char) == 127
            for char in value
        ):
            return False

        try:
            parsed = urlparse(value)
            host = parsed.hostname
            _ = parsed.port
        except ValueError:
            return False

        if parsed.scheme not in allowed_schemes or not parsed.netloc or not host:
            return False
        if (
            "@" in parsed.netloc
            or parsed.username is not None
            or parsed.password is not None
        ):
            return False
        if SystemConfigService._is_noncanonical_ipv4_numeric_host(host):
            return False

        return True

    @staticmethod
    def _split_csv(value: str) -> List[str]:
        return [item.strip() for item in (value or "").split(",") if item.strip()]

    def _build_notification_test_effective_map(
        self,
        *,
        items: Sequence[Dict[str, str]],
        mask_token: str,
    ) -> Dict[str, str]:
        """Merge saved/runtime config with unsaved notification test items."""
        allowed_keys = set(self._NOTIFICATION_TEST_KEY_MAP)
        effective = {
            key: value
            for key, value in self._build_display_config_map(
                self._manager.read_config_map()
            ).items()
            if key in allowed_keys
        }

        for raw_key, raw_value in os.environ.items():
            key = str(raw_key).upper()
            if key in allowed_keys:
                effective[key] = "" if raw_value is None else str(raw_value)

        for item in items:
            key = str(item.get("key", "")).strip().upper()
            if key not in allowed_keys:
                continue
            value = "" if item.get("value") is None else str(item.get("value"))
            if value == mask_token:
                continue
            effective[key] = value

        return effective

    def _get_missing_notification_test_keys(
        self,
        channel: str,
        effective_map: Dict[str, str],
    ) -> List[str]:
        """Return missing keys for a channel, honoring alternative key groups."""
        groups = self._NOTIFICATION_REQUIRED_KEY_GROUPS.get(channel, ())
        if not groups:
            return []

        missing_by_group: List[List[str]] = []
        for group in groups:
            missing = [
                key for key in group if not (effective_map.get(key) or "").strip()
            ]
            if not missing:
                return []
            missing_by_group.append(missing)

        if not missing_by_group:
            return []
        ranked_groups = []
        for group, missing in zip(groups, missing_by_group):
            present_count = len(group) - len(missing)
            ranked_groups.append((len(missing), -present_count, missing))
        ranked_groups.sort(key=lambda item: (item[0], item[1]))
        return ranked_groups[0][2]

    @staticmethod
    def _get_invalid_notification_test_config_message(
        channel: str,
        effective_map: Dict[str, str],
    ) -> Optional[str]:
        if channel == "ntfy":
            ntfy_url = (effective_map.get("NTFY_URL") or "").strip()
            if not ntfy_url:
                return None
            ntfy_server_url, ntfy_topic = resolve_ntfy_endpoint(ntfy_url)
            if ntfy_server_url and ntfy_topic:
                return None
            return "NTFY_URL 必须包含 topic path，例如 https://ntfy.sh/my-topic。"
        if channel == "gotify":
            gotify_url = (effective_map.get("GOTIFY_URL") or "").strip()
            if not gotify_url:
                return None
            if resolve_gotify_message_endpoint(gotify_url):
                return None
            return "GOTIFY_URL 必须是 Gotify server base URL，不包含 /message。"
        return None

    def _build_notification_test_config(self, effective_map: Dict[str, str]) -> Config:
        """Build an isolated Config instance for notification testing."""
        kwargs: Dict[str, Any] = {"stock_list": []}
        for key, (attr, value_type) in self._NOTIFICATION_TEST_KEY_MAP.items():
            if key not in effective_map:
                continue
            if (
                key == "DISCORD_CHANNEL_ID"
                and (effective_map.get("DISCORD_MAIN_CHANNEL_ID") or "").strip()
            ):
                continue
            raw_value = effective_map.get(key, "")
            kwargs[attr] = self._parse_notification_test_value(
                key, raw_value, value_type
            )
        return Config(**kwargs)

    def _parse_notification_test_value(
        self, key: str, value: str, value_type: str
    ) -> Any:
        if value_type == "csv":
            return self._split_csv(value)
        if value_type == "bool":
            return parse_env_bool(value, default=True)
        if value_type == "int":
            defaults = {
                "WECHAT_MAX_BYTES": 4000,
                "FEISHU_MAX_BYTES": 20000,
                "DISCORD_MAX_WORDS": 2000,
            }
            return parse_env_int(value, defaults.get(key, 0), field_name=key, minimum=1)
        stripped = (value or "").strip()
        return stripped or None

    def _dispatch_notification_test(
        self,
        *,
        channel: str,
        config: Config,
        effective_map: Dict[str, str],
        title: str,
        content: str,
        timeout_seconds: float,
    ) -> Dict[str, Any]:
        from src.notification_sender import (
            AstrbotSender,
            CustomWebhookSender,
            DiscordSender,
            EmailSender,
            FeishuSender,
            GotifySender,
            NtfySender,
            PushoverSender,
            PushplusSender,
            Serverchan3Sender,
            SlackSender,
            TelegramSender,
            WechatSender,
        )

        started_at = time.perf_counter()
        target = self._resolve_notification_test_target(channel, effective_map)
        titled_content = self._build_notification_test_content(title, content)

        if channel == "custom":
            attempts = CustomWebhookSender(config).test_custom_webhooks(
                titled_content,
                timeout_seconds=timeout_seconds,
            )
            latency_ms = int((time.perf_counter() - started_at) * 1000)
            success_count = sum(
                1 for attempt in attempts if bool(attempt.get("success"))
            )
            total_count = len(attempts)
            success = success_count > 0
            if success_count == total_count and total_count > 0:
                message = (
                    f"自定义 Webhook 通知测试成功（{success_count}/{total_count}）"
                )
            elif success_count > 0:
                message = (
                    f"自定义 Webhook 通知测试部分成功（{success_count}/{total_count}）"
                )
            else:
                message = (
                    f"自定义 Webhook 通知测试失败（{success_count}/{total_count}）"
                )
            return self._build_notification_test_result(
                success=success,
                message=message,
                error_code=None if success else "send_failed",
                stage="notification_send",
                retryable=any(bool(attempt.get("retryable")) for attempt in attempts),
                latency_ms=latency_ms,
                attempts=attempts,
            )

        dispatch = {
            "wechat": lambda: WechatSender(config).send_to_wechat(
                titled_content, timeout_seconds=timeout_seconds
            ),
            "feishu": lambda: FeishuSender(config).send_to_feishu(
                titled_content, timeout_seconds=timeout_seconds
            ),
            "telegram": lambda: TelegramSender(config).send_to_telegram(
                titled_content, timeout_seconds=timeout_seconds
            ),
            "email": lambda: EmailSender(config).send_to_email(
                content, subject=title, timeout_seconds=timeout_seconds
            ),
            "pushover": lambda: PushoverSender(config).send_to_pushover(
                content, title=title, timeout_seconds=timeout_seconds
            ),
            "ntfy": lambda: NtfySender(config).send_to_ntfy(
                content, title=title, timeout_seconds=timeout_seconds
            ),
            "gotify": lambda: GotifySender(config).send_to_gotify(
                content, title=title, timeout_seconds=timeout_seconds
            ),
            "pushplus": lambda: PushplusSender(config).send_to_pushplus(
                content, title=title, timeout_seconds=timeout_seconds
            ),
            "serverchan3": lambda: Serverchan3Sender(config).send_to_serverchan3(
                content, title=title, timeout_seconds=timeout_seconds
            ),
            "discord": lambda: DiscordSender(config).send_to_discord(
                titled_content, timeout_seconds=timeout_seconds
            ),
            "slack": lambda: SlackSender(config).send_to_slack(
                titled_content, timeout_seconds=timeout_seconds
            ),
            "astrbot": lambda: AstrbotSender(config).send_to_astrbot(
                titled_content, timeout_seconds=timeout_seconds
            ),
        }

        ok = bool(dispatch[channel]())
        latency_ms = int((time.perf_counter() - started_at) * 1000)
        attempt = {
            "channel": channel,
            "success": ok,
            "message": "通知测试发送成功" if ok else "通知测试发送失败",
            "target": target,
            "error_code": None if ok else "send_failed",
            "stage": "notification_send",
            "retryable": False,
            "latency_ms": latency_ms,
        }
        return self._build_notification_test_result(
            success=ok,
            message=f"{channel} 通知测试成功" if ok else f"{channel} 通知测试失败",
            error_code=None if ok else "send_failed",
            stage="notification_send",
            retryable=False,
            latency_ms=latency_ms,
            attempts=[attempt],
        )

    @staticmethod
    def _build_notification_test_content(title: str, content: str) -> str:
        title = title.strip()
        content = content.strip()
        return f"{title}\n\n{content}" if title else content

    def _resolve_notification_test_target(
        self, channel: str, effective_map: Dict[str, str]
    ) -> str:
        for key in self._NOTIFICATION_TEST_TARGET_KEYS.get(channel, ()):
            raw_value = (effective_map.get(key) or "").strip()
            if not raw_value:
                continue
            if key == "CUSTOM_WEBHOOK_URLS":
                first_url = (
                    self._split_csv(raw_value)[0] if self._split_csv(raw_value) else ""
                )
                return self._mask_notification_target(first_url, source_key=key)
            return self._mask_notification_target(raw_value, source_key=key)
        return channel

    @classmethod
    def _build_notification_test_result(
        cls,
        *,
        success: bool,
        message: str,
        error_code: Optional[str],
        stage: Optional[str],
        retryable: bool,
        latency_ms: Optional[int],
        attempts: Sequence[Dict[str, Any]],
    ) -> Dict[str, Any]:
        sanitized_attempts = [
            cls._sanitize_notification_attempt(attempt) for attempt in attempts
        ]
        return {
            "success": success,
            "message": cls._sanitize_notification_text(message),
            "error_code": error_code,
            "stage": stage,
            "retryable": retryable,
            "latency_ms": latency_ms,
            "attempts": sanitized_attempts,
        }

    @classmethod
    def _sanitize_notification_attempt(cls, attempt: Dict[str, Any]) -> Dict[str, Any]:
        sanitized = dict(attempt)
        if "message" in sanitized:
            sanitized["message"] = cls._sanitize_notification_text(sanitized["message"])
        if "target" in sanitized:
            sanitized["target"] = cls._mask_notification_target(
                str(sanitized.get("target") or "")
            )
        return sanitized

    @classmethod
    def _sanitize_notification_text(cls, text: Any) -> str:
        sanitized = cls._sanitize_llm_error_text(text)
        if not sanitized:
            return ""
        sanitized = re.sub(r"(?i)(bearer\s+)[a-z0-9._\-:]+", r"\1[REDACTED]", sanitized)
        sanitized = re.sub(
            r"(?i)(token|secret|password|sendkey)([=:]\s*)[^\s,;&]+",
            r"\1\2[REDACTED]",
            sanitized,
        )
        sanitized = re.sub(
            r"https?://[^\s]+",
            lambda match: cls._mask_notification_target(match.group(0)),
            sanitized,
        )
        return sanitized[:300]

    @staticmethod
    def _mask_notification_target(
        target: str, *, source_key: Optional[str] = None
    ) -> str:
        value = (target or "").strip()
        if not value:
            return ""
        source_key_upper = (source_key or "").upper()
        sensitive_source = any(
            marker in source_key_upper
            for marker in (
                "TOKEN",
                "PASSWORD",
                "SECRET",
                "SENDKEY",
                "USER_KEY",
                "API_KEY",
            )
        )
        parsed = urlparse(value)
        if not parsed.scheme or not parsed.netloc:
            if sensitive_source:
                return "***"
            if len(value) > 10:
                return f"{value[:3]}***{value[-2:]}"
            return value

        safe_netloc = parsed.netloc.rsplit("@", 1)[-1]
        safe_segments: List[str] = []
        path_segments = parsed.path.split("/")
        last_non_empty_index = next(
            (
                index
                for index in range(len(path_segments) - 1, -1, -1)
                if path_segments[index]
            ),
            -1,
        )
        for index, segment in enumerate(path_segments):
            if not segment:
                safe_segments.append(segment)
                continue
            lower = segment.lower()
            looks_secret = (
                (source_key_upper == "NTFY_URL" and index == last_non_empty_index)
                or len(segment) >= 16
                or lower.startswith("bot")
                or "token" in lower
                or "sendkey" in lower
                or "secret" in lower
                or re.search(r"[a-zA-Z].*\d|\d.*[a-zA-Z]", segment) is not None
                and len(segment) >= 10
            )
            if looks_secret:
                safe_segments.append("***")
            else:
                safe_segments.append(segment)

        query = ""
        if parsed.query:
            query = "&".join(
                f"{part.split('=', 1)[0]}=***" if "=" in part else "***"
                for part in parsed.query.split("&")
                if part
            )
        return urlunparse(
            parsed._replace(
                netloc=safe_netloc,
                path="/".join(safe_segments),
                query=query,
                fragment="",
            )
        )

    @staticmethod
    def _classify_notification_exception(exc: Exception) -> Tuple[str, bool]:
        if isinstance(exc, requests.exceptions.Timeout):
            return "timeout", True
        if isinstance(exc, requests.exceptions.ConnectionError):
            return "network_error", True
        if isinstance(exc, requests.exceptions.RequestException):
            return "network_error", True
        return "unexpected_error", False

    @staticmethod
    def _setup_check(
        key: str,
        title: str,
        category: str,
        required: bool,
        status: str,
        message: str,
        next_step: Optional[str] = None,
    ) -> Dict[str, Any]:
        return {
            "key": key,
            "title": title,
            "category": category,
            "required": required,
            "status": status,
            "message": message,
            "next_step": next_step,
        }

    @staticmethod
    def _is_setup_relevant_env_key(key: str) -> bool:
        if key in {
            "STOCK_LIST",
            "DATABASE_PATH",
            "LITELLM_CONFIG",
            "LITELLM_MODEL",
            "LITELLM_FALLBACK_MODELS",
            "AGENT_LITELLM_MODEL",
            "VISION_MODEL",
            "OPENAI_BASE_URL",
            "OLLAMA_API_BASE",
            "FEISHU_STREAM_ENABLED",
        }:
            return True
        prefixes = (
            "LLM_",
            "GEMINI_",
            "OPENAI_",
            "ANTHROPIC_",
            "DEEPSEEK_",
            "OLLAMA_",
            "FEISHU_",
            "TELEGRAM_",
            "EMAIL_",
            "DISCORD_",
            "SLACK_",
            "DINGTALK_",
            "WECHAT_",
            "PUSHOVER_",
            "NTFY_",
            "GOTIFY_",
            "PUSHPLUS_",
            "SERVERCHAN",
            "CUSTOM_WEBHOOK",
            "WECOM_",
            "ASTRBOT_",
        )
        return (
            key.startswith(prefixes)
            or key.endswith("_API_KEY")
            or key.endswith("_API_KEYS")
        )

    def _build_setup_effective_config_map(self) -> Dict[str, str]:
        """Combine saved `.env` values with injected runtime env values for status checks."""
        saved_map = self._build_display_config_map(self._manager.read_config_map())
        effective_map = dict(saved_map)
        registered_keys = {key.upper() for key in get_registered_field_keys()}
        registered_keys.update(
            key for names in self._DIRECT_PROVIDER_CREDENTIAL_ENV.values() for key in names
        )
        registered_keys.update(self._AWS_STATIC_CREDENTIAL_ENV)

        for raw_key, raw_value in os.environ.items():
            key = str(raw_key).upper()
            value = "" if raw_value is None else str(raw_value)
            if key in registered_keys or self._is_setup_relevant_env_key(key):
                effective_map[key] = value

        return self._build_display_config_map(effective_map)

    @staticmethod
    def _has_any_config_value(
        effective_map: Dict[str, str], keys: Sequence[str]
    ) -> bool:
        return any((effective_map.get(key) or "").strip() for key in keys)

    @staticmethod
    def _has_valid_ntfy_endpoint(effective_map: Dict[str, str]) -> bool:
        ntfy_server_url, ntfy_topic = resolve_ntfy_endpoint(
            effective_map.get("NTFY_URL")
        )
        return bool(ntfy_server_url and ntfy_topic)

    @staticmethod
    def _has_valid_gotify_config(effective_map: Dict[str, str]) -> bool:
        return bool(
            resolve_gotify_message_endpoint(effective_map.get("GOTIFY_URL"))
            and (effective_map.get("GOTIFY_TOKEN") or "").strip()
        )

    @classmethod
    def _anspire_legacy_llm_enabled(cls, effective_map: Dict[str, str]) -> bool:
        if not parse_env_bool(effective_map.get("ANSPIRE_LLM_ENABLED"), default=True):
            return False
        for name in cls._split_csv(effective_map.get("LLM_CHANNELS") or ""):
            if name.strip().lower() != "anspire":
                continue
            enabled_raw = effective_map.get("LLM_ANSPIRE_ENABLED")
            if not (enabled_raw or "").strip():
                enabled_raw = effective_map.get("ANSPIRE_LLM_ENABLED")
            return parse_env_bool(enabled_raw, default=True)
        return True

    @classmethod
    def _anspire_legacy_shared_keys(cls, effective_map: Dict[str, str]) -> List[str]:
        """Parsed shared Anspire LLM keys while the legacy gateway path is enabled.

        Uses the shared channel key parser so a comma/whitespace-only
        ``ANSPIRE_API_KEYS`` counts as uncredentialed everywhere (runtime
        channel loading already applies the same rule via
        ``read_llm_channel_env_fields``).
        """
        if not cls._anspire_legacy_llm_enabled(effective_map):
            return []
        return llm_channel_effective_api_keys(
            effective_map.get("ANSPIRE_API_KEYS"), None
        )

    @classmethod
    def _provider_has_setup_credentials(
        cls, provider: str, effective_map: Dict[str, str]
    ) -> bool:
        normalized = canonicalize_llm_channel_protocol(provider)
        if normalized == "ollama":
            return True
        if normalized == "gemini" or normalized == "vertex_ai":
            return cls._has_any_config_value(
                effective_map, ("GEMINI_API_KEYS", "GEMINI_API_KEY")
            )
        if normalized == "anthropic":
            return cls._has_any_config_value(
                effective_map, ("ANTHROPIC_API_KEYS", "ANTHROPIC_API_KEY")
            )
        if normalized == "deepseek":
            return cls._has_any_config_value(
                effective_map, ("DEEPSEEK_API_KEYS", "DEEPSEEK_API_KEY")
            )
        if normalized == "openai":
            if cls._has_any_config_value(
                effective_map, ("OPENAI_API_KEYS", "OPENAI_API_KEY", "AIHUBMIX_KEY")
            ):
                return True
            if cls._anspire_legacy_shared_keys(effective_map):
                return True
            base_url = (effective_map.get("OPENAI_BASE_URL") or "").strip()
            return channel_allows_empty_api_key("openai", base_url)

        env_prefix = normalized.upper().replace("-", "_")
        return cls._has_any_config_value(
            effective_map,
            (f"{env_prefix}_API_KEYS", f"{env_prefix}_API_KEY"),
        )

    @classmethod
    def _has_setup_runtime_source_for_model(
        cls, model: str, effective_map: Dict[str, str]
    ) -> bool:
        normalized_model = (model or "").strip()
        if not normalized_model:
            return False
        provider = _get_litellm_provider(normalized_model)
        return cls._provider_has_setup_credentials(provider, effective_map)

    @classmethod
    def _infer_setup_legacy_primary_model(cls, effective_map: Dict[str, str]) -> str:
        if cls._has_any_config_value(
            effective_map, ("GEMINI_API_KEYS", "GEMINI_API_KEY")
        ):
            model = (
                effective_map.get("GEMINI_MODEL") or "gemini-3.1-pro-preview"
            ).strip()
            return model if "/" in model else f"gemini/{model}"
        if cls._has_any_config_value(
            effective_map, ("ANTHROPIC_API_KEYS", "ANTHROPIC_API_KEY")
        ):
            model = (
                effective_map.get("ANTHROPIC_MODEL") or "claude-sonnet-4-6"
            ).strip()
            return model if "/" in model else f"anthropic/{model}"
        if cls._has_any_config_value(
            effective_map, ("DEEPSEEK_API_KEYS", "DEEPSEEK_API_KEY")
        ):
            return "deepseek/deepseek-chat"
        if cls._has_any_config_value(
            effective_map, ("OPENAI_API_KEYS", "OPENAI_API_KEY", "AIHUBMIX_KEY")
        ):
            model = (
                effective_map.get("OPENAI_MODEL") or "MiniMax-M3.1-Flash"
            ).strip()
            return model if "/" in model else f"openai/{model}"
        if cls._anspire_legacy_shared_keys(effective_map):
            model = (
                effective_map.get("ANSPIRE_LLM_MODEL")
                or effective_map.get("OPENAI_MODEL")
                or ANSPIRE_LLM_MODEL_DEFAULT
            ).strip()
            return model if "/" in model else f"openai/{model}"
        if (effective_map.get("OLLAMA_API_BASE") or "").strip():
            model = (effective_map.get("OLLAMA_MODEL") or "").strip()
            return (
                model
                if model.startswith("ollama/")
                else (f"ollama/{model}" if model else "ollama/local")
            )
        return ""

    def _resolve_setup_primary_model(
        self, effective_map: Dict[str, str]
    ) -> Tuple[str, str]:
        explicit_model = (effective_map.get("LITELLM_MODEL") or "").strip()
        # Source priority mirrors runtime loading: a usable LiteLLM YAML wins
        # and env channels (and legacy provider detection) are not consulted
        # at all, so broken env values cannot break a YAML-backed setup.
        source, settings_models, declared_unavailable = (
            SystemConfigService._resolve_llm_settings_models(effective_map)
        )
        yaml_models = settings_models if source == "yaml" else []
        channel_models = settings_models if source == "channel" else []

        if explicit_model:
            if SystemConfigService._direct_model_available(
                explicit_model, declared_unavailable, effective_map
            ):
                return explicit_model, "explicit"
            if yaml_models:
                if explicit_model not in set(yaml_models):
                    return "", "主模型未出现在当前 LiteLLM YAML model_list 中"
                return explicit_model, "explicit"
            if channel_models and explicit_model not in set(channel_models):
                return "", "主模型未出现在当前启用渠道模型列表中"
            if channel_models or (
                not _uses_direct_env_provider(explicit_model)
                and self._has_setup_runtime_source_for_model(
                    explicit_model, effective_map
                )
            ):
                return explicit_model, "explicit"
            return "", "主模型缺少可用渠道或匹配的 API Key"

        if yaml_models:
            return yaml_models[0], "yaml"
        if channel_models:
            return channel_models[0], "channel"

        legacy_model = self._infer_setup_legacy_primary_model(effective_map)
        if legacy_model:
            return legacy_model, "legacy"

        return "", "尚未检测到主模型配置"

    def _build_setup_primary_llm_check(
        self, effective_map: Dict[str, str]
    ) -> Dict[str, Any]:
        model, source = self._resolve_setup_primary_model(effective_map)
        if model:
            source_label = {
                "explicit": "显式主模型",
                "yaml": "LiteLLM YAML",
                "channel": "LLM 渠道",
                "legacy": "legacy provider",
            }.get(source, source)
            return self._setup_check(
                "llm_primary",
                "LLM 主渠道",
                "ai_model",
                True,
                "configured",
                f"已检测到 {source_label}: {model}",
            )
        return self._setup_check(
            "llm_primary",
            "LLM 主渠道",
            "ai_model",
            True,
            "needs_action",
            source,
            "请配置 LITELLM_MODEL、LLM_CHANNELS、LITELLM_CONFIG 或 legacy provider API Key。",
        )

    def _build_setup_agent_llm_check(
        self,
        effective_map: Dict[str, str],
        primary_check: Dict[str, Any],
    ) -> Dict[str, Any]:
        agent_model_raw = (effective_map.get("AGENT_LITELLM_MODEL") or "").strip()
        if not agent_model_raw:
            if primary_check["status"] == "configured":
                return self._setup_check(
                    "llm_agent",
                    "Agent 渠道",
                    "agent",
                    True,
                    "inherited",
                    "未单独配置 Agent 主模型，将继承 LLM 主渠道。",
                )
            return self._setup_check(
                "llm_agent",
                "Agent 渠道",
                "agent",
                True,
                "needs_action",
                "Agent 未配置独立模型，且 LLM 主渠道尚不可用。",
                "请先补齐 LLM 主渠道配置。",
            )

        _source, settings_models, declared_unavailable = (
            SystemConfigService._resolve_llm_settings_models(effective_map)
        )
        configured_models = set(settings_models)
        agent_model = normalize_agent_litellm_model(
            agent_model_raw, configured_models=configured_models
        )
        if SystemConfigService._direct_model_available(
            agent_model, declared_unavailable, effective_map
        ):
            return self._setup_check(
                "llm_agent",
                "Agent 渠道",
                "agent",
                True,
                "configured",
                f"已配置 Agent 主模型: {agent_model}",
            )
        if (
            not configured_models
            and not _uses_direct_env_provider(agent_model)
            and self._has_setup_runtime_source_for_model(agent_model, effective_map)
        ) or agent_model in configured_models:
            return self._setup_check(
                "llm_agent",
                "Agent 渠道",
                "agent",
                True,
                "configured",
                f"已配置 Agent 主模型: {agent_model}",
            )

        return self._setup_check(
            "llm_agent",
            "Agent 渠道",
            "agent",
            True,
            "needs_action",
            f"Agent 主模型 {agent_model} 缺少可用渠道或匹配的 API Key。",
            "请调整 AGENT_LITELLM_MODEL 或补齐对应渠道配置。",
        )

    def _build_setup_stock_list_check(
        self, effective_map: Dict[str, str]
    ) -> Dict[str, Any]:
        stocks = self._split_csv(effective_map.get("STOCK_LIST") or "")
        if stocks:
            return self._setup_check(
                "stock_list",
                "自选股",
                "base",
                True,
                "configured",
                f"已配置 {len(stocks)} 只股票。",
            )
        return self._setup_check(
            "stock_list",
            "自选股",
            "base",
            True,
            "needs_action",
            "当前 STOCK_LIST 为空。",
            "请至少添加 1 只股票用于首次试跑。",
        )

    def _build_setup_notification_check(
        self, effective_map: Dict[str, str]
    ) -> Dict[str, Any]:
        configured = (
            self._has_any_config_value(
                effective_map, ("WECHAT_WEBHOOK_URL", "DISCORD_WEBHOOK_URL")
            )
            or is_feishu_static_env_configured(effective_map)
            or (
                self._has_any_config_value(effective_map, ("TELEGRAM_BOT_TOKEN",))
                and self._has_any_config_value(effective_map, ("TELEGRAM_CHAT_ID",))
            )
            or (
                self._has_any_config_value(effective_map, ("EMAIL_SENDER",))
                and self._has_any_config_value(effective_map, ("EMAIL_PASSWORD",))
            )
            or (
                self._has_any_config_value(effective_map, ("DINGTALK_APP_KEY",))
                and self._has_any_config_value(effective_map, ("DINGTALK_APP_SECRET",))
            )
            or (
                self._has_any_config_value(effective_map, ("DISCORD_BOT_TOKEN",))
                and self._has_any_config_value(
                    effective_map, ("DISCORD_MAIN_CHANNEL_ID", "DISCORD_CHANNEL_ID")
                )
            )
            or (
                self._has_any_config_value(effective_map, ("PUSHOVER_USER_KEY",))
                and self._has_any_config_value(effective_map, ("PUSHOVER_API_TOKEN",))
            )
            or self._has_any_config_value(effective_map, ("SLACK_WEBHOOK_URL",))
            or (
                self._has_any_config_value(effective_map, ("SLACK_BOT_TOKEN",))
                and self._has_any_config_value(effective_map, ("SLACK_CHANNEL_ID",))
            )
            or self._has_any_config_value(
                effective_map,
                (
                    "PUSHPLUS_TOKEN",
                    "SERVERCHAN3_SENDKEY",
                    "CUSTOM_WEBHOOK_URLS",
                    "WECOM_WEBHOOK_URL",
                    "ASTRBOT_URL",
                ),
            )
            or self._has_valid_ntfy_endpoint(effective_map)
            or self._has_valid_gotify_config(effective_map)
        )
        if configured:
            return self._setup_check(
                "notification",
                "通知渠道",
                "notification",
                False,
                "configured",
                "已检测到至少一个通知渠道配置。",
            )
        return self._setup_check(
            "notification",
            "通知渠道",
            "notification",
            False,
            "optional",
            "通知为可选项，未配置也不影响首次跑通。",
            "需要推送时可稍后配置飞书、Telegram、邮件或其他通知渠道。",
        )

    def _build_setup_storage_check(
        self, effective_map: Dict[str, str]
    ) -> Dict[str, Any]:
        db_path = Path(
            (effective_map.get("DATABASE_PATH") or "./data/stock_analysis.db").strip()
        ).expanduser()
        parent = db_path.parent if db_path.parent != Path("") else Path(".")
        probe = parent
        while not probe.exists() and probe != probe.parent:
            probe = probe.parent

        if not probe.exists() or not probe.is_dir():
            return self._setup_check(
                "storage",
                "数据库 / 本地存储",
                "system",
                True,
                "needs_action",
                f"数据库路径父目录不可用: {parent}",
                "请检查 DATABASE_PATH 或上级目录权限。",
            )

        if os.access(probe, os.W_OK):
            detail = f"数据库路径可用: {db_path}"
            if not parent.exists():
                detail = f"数据库上级目录可创建: {parent}"
            return self._setup_check(
                "storage",
                "数据库 / 本地存储",
                "system",
                True,
                "configured",
                detail,
            )

        return self._setup_check(
            "storage",
            "数据库 / 本地存储",
            "system",
            True,
            "needs_action",
            f"数据库路径上级目录不可写: {probe}",
            "请调整 DATABASE_PATH 或目录权限。",
        )

    @staticmethod
    def _is_safe_base_url(value: str) -> bool:
        """Block link-local and cloud metadata addresses to prevent SSRF.

        Allows localhost / private-LAN addresses (e.g. Ollama on 192.168.x.x)
        but blocks 169.254.x.x (AWS/Azure/GCP/Alibaba instance-metadata service)
        and other known metadata hostnames.
        """
        import ipaddress

        try:
            parsed = urlparse(value)
            raw_host = parsed.hostname or ""
        except ValueError:
            return False
        if not raw_host:
            return True
        host = SystemConfigService._normalize_hostname_for_security(raw_host)
        if not host:
            return False
        # Known cloud metadata hostnames
        _BLOCKED_HOSTS = frozenset(
            {
                "169.254.169.254",
                "metadata.google.internal",
                "100.100.100.200",
            }
        )
        if host in _BLOCKED_HOSTS:
            return False
        if SystemConfigService._is_noncanonical_ipv4_numeric_host(host):
            return False
        # Numeric IPs: block link-local range (169.254.0.0/16), including IPv4-mapped IPv6.
        try:
            addr = ipaddress.ip_address(host)
            candidate_addrs = [addr]
            mapped_addr = getattr(addr, "ipv4_mapped", None)
            if mapped_addr is not None:
                candidate_addrs.append(mapped_addr)
            for candidate_addr in candidate_addrs:
                if (
                    str(candidate_addr) in _BLOCKED_HOSTS
                    or candidate_addr.is_link_local
                ):
                    return False
        except ValueError:
            pass  # hostname, not an IP — already checked against blocklist above
        return True

    @staticmethod
    def _build_llm_models_url(base_url: str) -> str:
        """Convert a channel base URL into a `/models` endpoint."""
        if not SystemConfigService._is_valid_llm_base_url(base_url):
            raise ValueError("LLM channel base URL must be a valid absolute URL")
        if not SystemConfigService._is_safe_base_url(base_url):
            raise ValueError("LLM channel base URL points to a restricted address")

        parsed = urlparse(base_url)
        normalized = (parsed.path or "").rstrip("/")
        for suffix in ("/chat/completions", "/completions"):
            if normalized.endswith(suffix):
                normalized = normalized[: -len(suffix)]
                break
        if normalized.endswith("/models"):
            models_path = normalized or "/models"
        else:
            models_path = f"{normalized}/models" if normalized else "/models"
        models_url = urlunparse(
            parsed._replace(path=models_path, params="", query="", fragment="")
        )
        if not SystemConfigService._is_valid_llm_base_url(models_url):
            raise ValueError("LLM channel models URL must be a valid absolute URL")
        if not SystemConfigService._is_safe_base_url(models_url):
            raise ValueError("LLM channel models URL points to a restricted address")
        return models_url

    @staticmethod
    def _get_runtime_llm_temperature() -> float:
        """Return the current configured LLM temperature for ad-hoc channel tests."""
        config = Config._load_from_env()
        try:
            return float(getattr(config, "llm_temperature", 0.7))
        except (TypeError, ValueError):
            return 0.7

    @classmethod
    def _build_llm_channel_result(
        cls,
        *,
        success: bool,
        message: str,
        error: Optional[str],
        stage: Optional[str],
        error_code: Optional[str],
        retryable: Optional[bool],
        details: Optional[Dict[str, Any]] = None,
        resolved_protocol: Optional[str] = None,
        resolved_model: Optional[str] = None,
        models: Optional[List[str]] = None,
        latency_ms: Optional[int] = None,
        capability_results: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "success": success,
            "message": cls._sanitize_llm_error_text(message),
            "error": cls._sanitize_llm_error_text(error) if error else None,
            "stage": stage,
            "error_code": error_code,
            "retryable": retryable,
            "details": cls._sanitize_llm_details(details),
            "resolved_protocol": resolved_protocol,
            "latency_ms": latency_ms,
        }
        if resolved_model is not None or models is None:
            payload["resolved_model"] = resolved_model
        if models is not None:
            payload["models"] = models
        if capability_results is not None:
            payload["capability_results"] = cls._sanitize_llm_details(
                capability_results
            )
        return payload

    @staticmethod
    def _merge_llm_diagnostic_details(
        base_details: Optional[Dict[str, Any]],
        diagnostic: _LLMDiagnostic,
    ) -> Dict[str, Any]:
        details: Dict[str, Any] = dict(base_details or {})
        if diagnostic.reason:
            details.setdefault("reason", diagnostic.reason)
        details.update(diagnostic.details)
        return details

    @staticmethod
    def _sanitize_llm_error_text(text: Any) -> str:
        if text is None:
            return ""
        sanitized = str(text).strip()
        if not sanitized:
            return ""

        patterns = [
            (r"(?i)(authorization\s*[:=]\s*)(bearer\s+)?([^\s,;]+)", r"\1[REDACTED]"),
            (r"(?i)(api[_-]?key\s*[:=]\s*)([^\s,;]+)", r"\1[REDACTED]"),
            (r"(?i)(cookie\s*[:=]\s*)([^\s,;]+)", r"\1[REDACTED]"),
            (r"(?i)bearer\s+[a-z0-9._\-]+", "Bearer [REDACTED]"),
            (r"(?i)sk-[a-z0-9_\-]+", "[REDACTED]"),
        ]
        for pattern, replacement in patterns:
            sanitized = re.sub(pattern, replacement, sanitized)
        sanitized = " ".join(sanitized.split())
        return sanitized[:300]

    @classmethod
    def _sanitize_llm_details(cls, details: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        if not details:
            return {}
        sanitized: Dict[str, Any] = {}
        for key, value in details.items():
            if isinstance(value, str):
                sanitized[key] = cls._sanitize_llm_error_text(value)
            elif isinstance(value, dict):
                sanitized[key] = cls._sanitize_llm_details(value)
            elif isinstance(value, list):
                sanitized[key] = [
                    cls._sanitize_llm_error_text(item)
                    if isinstance(item, str)
                    else item
                    for item in value
                ]
            else:
                sanitized[key] = value
        return sanitized

    @staticmethod
    def _classify_llm_http_error(status_code: int, error_text: str) -> _LLMDiagnostic:
        lowered = (error_text or "").lower()
        if SystemConfigService._has_model_access_denied_signal(error_text or ""):
            return _LLMDiagnostic(
                "model_not_found",
                False,
                "Configured model is not available for this channel",
                "model_access_denied",
            )
        if "model" in lowered and any(
            token in lowered for token in ("not found", "does not exist", "unknown")
        ):
            return _LLMDiagnostic(
                "model_not_found",
                False,
                "Configured model could not be found on this channel",
                "model_not_found",
            )
        if status_code == 402 or any(
            token in lowered for token in ("billing", "balance", "insufficient balance")
        ):
            return _LLMDiagnostic(
                "quota",
                True,
                "LLM request was rejected by quota or billing limits",
                "insufficient_balance",
            )
        if any(
            token in lowered
            for token in ("quota", "insufficient_quota", "quota exceeded")
        ):
            return _LLMDiagnostic(
                "quota",
                True,
                "LLM request was rejected by quota or rate limiting",
                "quota_exceeded",
            )
        if status_code == 429 or any(
            token in lowered
            for token in ("rate limit", "too many requests", "rpm", "tpm")
        ):
            return _LLMDiagnostic(
                "quota",
                True,
                "LLM request was rejected by quota or rate limiting",
                "rate_limit",
            )
        if SystemConfigService._has_transport_blocked_signal(error_text or ""):
            return _LLMDiagnostic(
                "network_error",
                True,
                "LLM request failed before a valid response was returned",
                "network_error",
            )
        if SystemConfigService._has_request_blocked_signal(error_text or ""):
            return _LLMDiagnostic(
                "request_blocked",
                False,
                "LLM request was blocked by provider or gateway policy",
                "provider_blocked",
            )
        if status_code in {401, 403} or any(
            token in lowered
            for token in (
                "unauthorized",
                "forbidden",
                "invalid api key",
                "authentication",
            )
        ):
            return _LLMDiagnostic(
                "auth", False, "LLM authentication failed", "api_key_rejected"
            )
        if status_code == 404:
            return _LLMDiagnostic(
                "network_error",
                False,
                "LLM model discovery endpoint could not be found",
                "endpoint_not_found",
            )
        if any(token in lowered for token in ("timeout", "timed out")):
            return _LLMDiagnostic("timeout", True, "LLM request timed out", "timeout")
        return _LLMDiagnostic(
            "network_error",
            status_code >= 500,
            "LLM request failed before a valid response was returned",
            "http_error",
        )

    @staticmethod
    def _has_model_not_found_signal(text: str) -> bool:
        lowered = text.lower()

        model_candidates = [
            re.search(
                r"model\s+not\s+found\s*[:：]?\s*[`\"']?\s*([a-z0-9._/-]{2,})", lowered
            ),
            re.search(
                r"model\s*[`\"']?\s*([a-z0-9._/-]{2,})\s*[`\"']?\s+does\s+not\s+exist",
                lowered,
            ),
            re.search(
                r"model\s+does\s+not\s+exist\s*[:：]?\s*[`\"']?\s*([a-z0-9._/-]{2,})",
                lowered,
            ),
            re.search(
                r"unknown\s+model\s*[:：]?\s*[`\"']?\s*([a-z0-9._/-]{2,})", lowered
            ),
            re.search(
                r"no\s+such\s+model\s*[:：]?\s*[`\"']?\s*([a-z0-9._/-]{2,})", lowered
            ),
        ]

        for match in model_candidates:
            if not match:
                continue
            model_id = match.group(1).strip()
            if model_id and not model_id.startswith("/") and "http" not in model_id:
                return True

        return False

    @staticmethod
    def _has_model_access_denied_signal(text: str) -> bool:
        lowered = text.lower()
        if "model" not in lowered:
            return False

        # Best-effort classifier for observed provider messages. Keep it gated by
        # an explicit "model" mention plus access/disabled/unavailable signals so
        # unrelated provider-specific failures continue to use the fallback path.
        access_denied_tokens = (
            "not authorized",
            "not allowed",
            "access denied",
            "permission denied",
            "model disabled",
            "model is disabled",
            "disabled model",
            "model has been disabled",
            "model not enabled",
            "model not available",
            "model is not available",
        )
        return any(token in lowered for token in access_denied_tokens)

    @staticmethod
    def _has_request_blocked_signal(text: str) -> bool:
        lowered = text.lower()
        if SystemConfigService._has_transport_blocked_signal(lowered):
            return False
        blocked_tokens = (
            "your request was blocked",
            "the request was blocked",
            "request blocked by policy",
            "blocked by policy",
            "blocked due to policy",
            "moderation_blocked",
            "policy_blocked",
            "请求被拦截",
        )
        return any(token in lowered for token in blocked_tokens)

    @staticmethod
    def _has_transport_blocked_signal(text: str) -> bool:
        lowered = text.lower()
        transport_tokens = (
            "connection blocked",
            "connection request was blocked",
            "network blocked",
            "blocked by network policy",
            "blocked by firewall",
            "firewall blocked",
        )
        return any(token in lowered for token in transport_tokens)

    @staticmethod
    def _has_provider_prefix_mismatch_signal(text: str) -> bool:
        lowered = text.lower()
        mismatch_tokens = (
            "provider prefix",
            "llm provider not provided",
            "invalid provider",
            "unknown provider",
            "custom_llm_provider",
            "not a valid llm provider",
        )
        return any(token in lowered for token in mismatch_tokens)

    @staticmethod
    def _classify_llm_exception(exc: Exception) -> _LLMDiagnostic:
        exc_name = type(exc).__name__.lower()
        text = str(exc).lower()
        if (
            isinstance(exc, TimeoutError)
            or "timeout" in exc_name
            or "timed out" in text
        ):
            return _LLMDiagnostic("timeout", True, "LLM request timed out", "timeout")
        if any(
            token in text for token in ("billing", "balance", "insufficient balance")
        ):
            return _LLMDiagnostic(
                "quota",
                True,
                "LLM request was rejected by quota or billing limits",
                "insufficient_balance",
            )
        if any(
            token in text for token in ("quota", "insufficient_quota", "quota exceeded")
        ):
            return _LLMDiagnostic(
                "quota",
                True,
                "LLM request was rejected by quota or rate limiting",
                "quota_exceeded",
            )
        if "ratelimit" in exc_name or any(
            token in text for token in ("rate limit", "too many requests", "rpm", "tpm")
        ):
            return _LLMDiagnostic(
                "quota",
                True,
                "LLM request was rejected by quota or rate limiting",
                "rate_limit",
            )
        if SystemConfigService._has_provider_prefix_mismatch_signal(text):
            return _LLMDiagnostic(
                "model_not_found",
                False,
                "Configured model prefix does not match this channel",
                "provider_prefix_mismatch",
            )
        if SystemConfigService._has_model_access_denied_signal(str(exc)):
            return _LLMDiagnostic(
                "model_not_found",
                False,
                "Configured model is not available for this channel",
                "model_access_denied",
            )
        if SystemConfigService._has_request_blocked_signal(str(exc)):
            return _LLMDiagnostic(
                "request_blocked",
                False,
                "LLM request was blocked by provider or gateway policy",
                "provider_blocked",
            )
        if any(token in exc_name for token in ("auth", "permission")) or any(
            token in text
            for token in (
                "unauthorized",
                "forbidden",
                "invalid api key",
                "authentication",
            )
        ):
            return _LLMDiagnostic(
                "auth", False, "LLM authentication failed", "api_key_rejected"
            )
        if (
            ("notfound" in exc_name or "model" in text)
            and (
                "not found" in text
                or "does not exist" in text
                or "unknown model" in text
            )
            and SystemConfigService._has_model_not_found_signal(text)
        ):
            return _LLMDiagnostic(
                "model_not_found",
                False,
                "Configured model could not be found on this channel",
                "model_not_found",
            )
        if (
            "dns" in text
            or "name resolution" in text
            or "temporary failure in name resolution" in text
        ):
            return _LLMDiagnostic(
                "network_error",
                True,
                "LLM request failed before a valid response was returned",
                "dns_error",
            )
        if "refused" in text or "connection refused" in text:
            return _LLMDiagnostic(
                "network_error",
                True,
                "LLM request failed before a valid response was returned",
                "connection_refused",
            )
        if "ssl" in text or "tls" in text or "certificate" in text:
            return _LLMDiagnostic(
                "network_error",
                True,
                "LLM request failed before a valid response was returned",
                "tls_error",
            )
        if any(token in exc_name for token in ("connection", "network")) or any(
            token in text for token in ("connection", "network", "firewall")
        ):
            return _LLMDiagnostic(
                "network_error",
                True,
                "LLM request failed before a valid response was returned",
                "network_error",
            )
        return _LLMDiagnostic(
            "network_error", False, "LLM channel test failed", "unknown_error"
        )

    @staticmethod
    def _extract_llm_completion_content(
        response: Any,
    ) -> Tuple[str, Optional[str], Optional[str], Optional[str]]:
        if response is None:
            return (
                "",
                "empty_response",
                "Completion returned no response object",
                "null_response",
            )

        def _field(obj: Any, key: str) -> Any:
            # LiteLLM SDK 对象响应与原生传输的 dict 响应共用同一解释。
            if isinstance(obj, dict):
                return obj.get(key)
            return getattr(obj, key, None)

        choices = _field(response, "choices")
        if not choices:
            return (
                "",
                "format_error",
                "Completion response did not include choices",
                "malformed_choices",
            )

        choice = choices[0]
        content_blocks = _field(choice, "content_blocks")
        if content_blocks is None:
            message = _field(choice, "message")
            if message is not None:
                content_blocks = _field(message, "content_blocks")
        message = _field(choice, "message")
        if content_blocks is not None:
            text_parts: List[str] = []
            for block in content_blocks:
                if _field(block, "type") == "text":
                    text = _field(block, "text") or ""
                    if text:
                        text_parts.append(str(text))
                else:
                    nested = _field(block, "content")
                    if isinstance(nested, str) and nested:
                        text_parts.append(nested)
            content = "".join(text_parts).strip()
            if content:
                return content, None, None, None

        if message is None:
            return (
                "",
                "format_error",
                "Completion response did not include a message object",
                "malformed_choices",
            )
        raw_content = _field(message, "content")
        if raw_content is None and not (
            isinstance(message, dict) and "content" in message
        ) and not hasattr(message, "content"):
            return (
                "",
                "format_error",
                "Completion message did not include a content field",
                "malformed_choices",
            )
        if raw_content is None:
            return (
                "",
                "empty_response",
                "Completion returned null message content",
                "null_content",
            )
        content = str(raw_content).strip()
        if not content:
            return (
                "",
                "empty_response",
                "Completion returned an empty message content",
                "empty_content",
            )
        return content, None, None, None

    @staticmethod
    def _extract_llm_discovery_error(response: requests.Response) -> str:
        """Extract a concise error message from a failed model discovery response."""
        try:
            payload = response.json()
        except ValueError:
            payload = None

        if isinstance(payload, dict):
            error_payload = payload.get("error")
            if isinstance(error_payload, dict):
                message = str(
                    error_payload.get("message") or error_payload.get("code") or ""
                ).strip()
                if message:
                    return message

            message = str(payload.get("message") or payload.get("detail") or "").strip()
            if message:
                return message

        text = response.text.strip()
        if text:
            return text[:200]
        return f"HTTP {response.status_code}"

    @staticmethod
    def _extract_discovered_llm_models(payload: Any) -> List[str]:
        """Normalize common `/models` response shapes into a unique model ID list."""
        raw_models: List[Any] = []
        if isinstance(payload, dict):
            if isinstance(payload.get("data"), list):
                raw_models = payload["data"]
            elif isinstance(payload.get("models"), list):
                raw_models = payload["models"]
        elif isinstance(payload, list):
            raw_models = payload

        models: List[str] = []
        seen: Set[str] = set()
        for entry in raw_models:
            if isinstance(entry, str):
                model_id = entry.strip()
            elif isinstance(entry, dict):
                model_id = str(
                    entry.get("id") or entry.get("model") or entry.get("name") or ""
                ).strip()
            else:
                model_id = ""

            if not model_id or model_id in seen:
                continue

            seen.add(model_id)
            models.append(model_id)

        return models

    @staticmethod
    def _validate_cross_field(
        effective_map: Dict[str, str], updated_keys: Set[str]
    ) -> List[Dict[str, Any]]:
        """Validate dependencies across multiple keys."""
        issues: List[Dict[str, Any]] = []

        token_value = (effective_map.get("TELEGRAM_BOT_TOKEN") or "").strip()
        chat_id_value = (effective_map.get("TELEGRAM_CHAT_ID") or "").strip()
        if (
            token_value
            and not chat_id_value
            and (
                "TELEGRAM_BOT_TOKEN" in updated_keys
                or "TELEGRAM_CHAT_ID" in updated_keys
            )
        ):
            issues.append(
                {
                    "key": "TELEGRAM_CHAT_ID",
                    "code": "missing_dependency",
                    "message": "TELEGRAM_CHAT_ID is required when TELEGRAM_BOT_TOKEN is set",
                    "severity": "error",
                    "expected": "non-empty TELEGRAM_CHAT_ID",
                    "actual": chat_id_value,
                }
            )

        feishu_relevant_keys = {
            "FEISHU_APP_ID",
            "FEISHU_APP_SECRET",
            "FEISHU_WEBHOOK_URL",
            "FEISHU_WEBHOOK_SECRET",
            "FEISHU_WEBHOOK_KEYWORD",
            "FEISHU_STREAM_ENABLED",
            "FEISHU_FOLDER_TOKEN",
            "FEISHU_CHAT_ID",
        }
        has_feishu_app_id = bool((effective_map.get("FEISHU_APP_ID") or "").strip())
        has_feishu_app_secret = bool(
            (effective_map.get("FEISHU_APP_SECRET") or "").strip()
        )
        has_feishu_app_credentials_complete = (
            has_feishu_app_id and has_feishu_app_secret
        )
        has_feishu_app_credentials = has_feishu_app_id or has_feishu_app_secret
        has_feishu_folder_token = bool(
            (effective_map.get("FEISHU_FOLDER_TOKEN") or "").strip()
        )
        has_feishu_full_cloud_doc_credentials = (
            has_feishu_app_credentials_complete and has_feishu_folder_token
        )
        # Match runtime semantics: Config.from_env only enables stream mode
        # when the value is exactly "true" (case-insensitive).
        feishu_stream_enabled = (
            effective_map.get("FEISHU_STREAM_ENABLED") or "false"
        ).strip().lower() == "true"
        has_feishu_stream_route = (
            feishu_stream_enabled and has_feishu_app_credentials_complete
        )
        has_feishu_app_bot_route = is_feishu_app_bot_env_configured(effective_map)
        if (
            has_feishu_app_credentials
            and not has_feishu_full_cloud_doc_credentials
            and not is_feishu_static_env_configured(effective_map)
            and not has_feishu_stream_route
            and not has_feishu_app_bot_route
            and (updated_keys & feishu_relevant_keys)
        ):
            issues.append(
                {
                    "key": "FEISHU_CHAT_ID",
                    "code": "feishu_mode_mismatch",
                    "message": (
                        "仅配置 FEISHU_APP_ID / FEISHU_APP_SECRET 不会开启飞书静态通知；"
                        "App Bot 主动推送需要同时配置 FEISHU_CHAT_ID，"
                        "Webhook 推送请填写 FEISHU_WEBHOOK_URL；"
                        "事件订阅请使用 FEISHU_STREAM_ENABLED=true 并完成应用发布与权限配置。"
                    ),
                    "severity": "warning",
                    "expected": (
                        "static notification: FEISHU_WEBHOOK_URL or "
                        "FEISHU_APP_ID + FEISHU_APP_SECRET + FEISHU_CHAT_ID; "
                        "event subscription: FEISHU_STREAM_ENABLED=true"
                    ),
                    "actual": "app credentials without notification target",
                }
            )

        issues.extend(
            SystemConfigService._validate_llm_channel_map(
                effective_map=effective_map,
                updated_keys=updated_keys,
            )
        )
        issues.extend(
            SystemConfigService._validate_llm_runtime_selection(
                effective_map=effective_map
            )
        )

        if parse_env_bool(
            effective_map.get("NOTIFICATION_DAILY_DIGEST_ENABLED"), default=False
        ):
            issues.append(
                {
                    "key": "NOTIFICATION_DAILY_DIGEST_ENABLED",
                    "code": "reserved_notification_daily_digest",
                    "message": (
                        "NOTIFICATION_DAILY_DIGEST_ENABLED is reserved; "
                        "the current P4 implementation does not send daily digests."
                    ),
                    "severity": "warning",
                    "expected": "reserved flag only",
                    "actual": effective_map.get(
                        "NOTIFICATION_DAILY_DIGEST_ENABLED", ""
                    ),
                }
            )

        return issues

    @staticmethod
    def _validate_llm_channel_map(
        effective_map: Dict[str, str], updated_keys: Set[str]
    ) -> List[Dict[str, Any]]:
        """Validate channel-style LLM configuration stored in `.env`."""
        issues: List[Dict[str, Any]] = []
        if SystemConfigService._uses_litellm_yaml(effective_map):
            return issues

        raw_channels = (effective_map.get("LLM_CHANNELS") or "").strip()
        if not raw_channels:
            return issues

        normalized_names: List[str] = []
        seen_names: Set[str] = set()
        for raw_name in raw_channels.split(","):
            name = raw_name.strip()
            if not name:
                continue
            if not re.fullmatch(r"[A-Za-z0-9_]+", name):
                issues.append(
                    {
                        "key": "LLM_CHANNELS",
                        "code": "invalid_channel_name",
                        "message": f"LLM channel name '{name}' may only contain letters, numbers, and underscores",
                        "severity": "error",
                        "expected": "letters/numbers/underscores",
                        "actual": name,
                    }
                )
                continue

            normalized_upper = name.upper()
            if normalized_upper in seen_names:
                issues.append(
                    {
                        "key": "LLM_CHANNELS",
                        "code": "duplicate_channel_name",
                        "message": f"LLM channel '{name}' is declared more than once",
                        "severity": "error",
                        "expected": "unique channel names",
                        "actual": raw_channels,
                    }
                )
                continue

            seen_names.add(normalized_upper)
            normalized_names.append(name)

        for name in normalized_names:
            prefix = f"LLM_{name.upper()}"
            fields = read_llm_channel_env_fields(name, effective_map.get)
            protocol_value = fields.protocol_raw
            base_url_value = fields.base_url
            api_key_value = ", ".join(fields.api_keys)
            models_value = fields.raw_models
            enabled = fields.enabled
            issues.extend(
                SystemConfigService._validate_llm_channel_definition(
                    channel_name=name,
                    protocol_value=protocol_value,
                    base_url_value=base_url_value,
                    api_key_value=api_key_value,
                    model_values=models_value,
                    enabled=enabled,
                    field_prefix=prefix,
                    require_complete=enabled,
                )
            )

        return issues

    @staticmethod
    def _collect_llm_channel_model_availability(
        effective_map: Dict[str, str]
    ) -> Tuple[List[str], Set[str]]:
        """One pass over channel-style env values, mirroring runtime loading.

        Returns ``(available, declared_unavailable)``: normalized models from
        channels the runtime would load (enabled, credentials present or the
        endpoint runs keyless), and normalized models explicitly declared by
        enabled channels whose credentials are missing — the runtime keeps
        skipping those channels, but their declarations still pin the model
        to that channel. Channels without models are skipped before any URL
        or keyless check, and a model available from any credentialed channel
        wins over its uncredentialed declaration. When the channel protocol
        did not resolve, only already-qualified names (``provider/model``)
        are collected — the same rule validation applies.
        """
        raw_channels = (effective_map.get("LLM_CHANNELS") or "").strip()
        if not raw_channels:
            return [], set()

        models: List[str] = []
        seen: Set[str] = set()
        declared: Set[str] = set()
        for name in SystemConfigService._split_csv(raw_channels):
            fields = read_llm_channel_env_fields(name, effective_map.get)
            if not fields.enabled:
                continue
            if not fields.raw_models:
                continue
            resolved_protocol = fields.resolved_protocol()
            usable = fields.has_credentials_or_allows_empty(resolved_protocol)
            for model in fields.raw_models:
                if not resolved_protocol and "/" not in model:
                    continue
                normalized_model = normalize_llm_channel_model(
                    model, resolved_protocol, fields.base_url
                )
                if not normalized_model:
                    continue
                if usable:
                    if normalized_model not in seen:
                        seen.add(normalized_model)
                        models.append(normalized_model)
                else:
                    declared.add(normalized_model)

        return models, declared - seen

    @staticmethod
    def _resolve_llm_settings_models(
        effective_map: Dict[str, str]
    ) -> Tuple[str, List[str], Set[str]]:
        """Resolve the authoritative selectable-model source for settings views.

        A usable LiteLLM YAML wins and env channels are skipped entirely;
        otherwise env channels supply the available list plus the models
        declared by enabled channels that are missing credentials. Returns
        ``(source, models, declared_unavailable)`` with source ``"yaml"``,
        ``"channel"`` or ``""``.
        """
        yaml_models = SystemConfigService._collect_yaml_models_from_map(effective_map)
        if yaml_models:
            return "yaml", yaml_models, set()
        models, declared = SystemConfigService._collect_llm_channel_model_availability(
            effective_map
        )
        return ("channel" if models else ""), models, declared

    @staticmethod
    def _uses_litellm_yaml(effective_map: Dict[str, str]) -> bool:
        """Return True when a valid LiteLLM YAML config takes precedence over channels."""
        config_path = (effective_map.get("LITELLM_CONFIG") or "").strip()
        if not config_path:
            return False
        return bool(Config._parse_litellm_yaml(config_path))

    @staticmethod
    def _collect_yaml_models_from_map(effective_map: Dict[str, str]) -> List[str]:
        """Collect declared router model names from LiteLLM YAML config."""
        config_path = (effective_map.get("LITELLM_CONFIG") or "").strip()
        if not config_path:
            return []
        return get_configured_llm_models(Config._parse_litellm_yaml(config_path))

    @staticmethod
    def _has_legacy_key_for_provider(
        provider: str, effective_map: Dict[str, str]
    ) -> bool:
        """Return True when legacy env config can still back the provider."""
        normalized_provider = canonicalize_llm_channel_protocol(provider)
        if normalized_provider in {"gemini", "vertex_ai"}:
            return bool(
                (effective_map.get("GEMINI_API_KEYS") or "").strip()
                or (effective_map.get("GEMINI_API_KEY") or "").strip()
            )
        if normalized_provider == "anthropic":
            return bool(
                (effective_map.get("ANTHROPIC_API_KEYS") or "").strip()
                or (effective_map.get("ANTHROPIC_API_KEY") or "").strip()
            )
        if normalized_provider == "deepseek":
            return bool(
                (effective_map.get("DEEPSEEK_API_KEYS") or "").strip()
                or (effective_map.get("DEEPSEEK_API_KEY") or "").strip()
            )
        if normalized_provider == "openai":
            return bool(
                (effective_map.get("OPENAI_API_KEYS") or "").strip()
                or (effective_map.get("AIHUBMIX_KEY") or "").strip()
                or (effective_map.get("OPENAI_API_KEY") or "").strip()
                or SystemConfigService._anspire_legacy_shared_keys(effective_map)
            )
        return False

    # Explicit AWS environment credentials shared by Bedrock and SageMaker.
    _AWS_STATIC_CREDENTIAL_ENV = ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY")

    # Exceptions to the conventional <PROVIDER>_API_KEY name in LiteLLM.
    _DIRECT_PROVIDER_CREDENTIAL_ENV: Dict[str, Tuple[str, ...]] = {
        "together_ai": (
            "TOGETHERAI_API_KEY",
            "TOGETHER_API_KEY",
            "TOGETHER_AI_TOKEN",
            "TOGETHER_AI_API_KEY",
        ),
        "fireworks_ai": (
            "FIREWORKS_API_KEY",
            "FIREWORKSAI_API_KEY",
            "FIREWORKS_AI_TOKEN",
            "FIREWORKS_AI_API_KEY",
        ),
        "friendliai": ("FRIENDLI_TOKEN", "FRIENDLIAI_API_KEY"),
        "azure": ("AZURE_OPENAI_API_KEY", "AZURE_API_KEY", "AZURE_AD_TOKEN"),
        "azure_ai": ("AZURE_AI_API_KEY", "AZURE_AD_TOKEN"),
        "replicate": ("REPLICATE_API_TOKEN", "REPLICATE_API_KEY"),
        "huggingface": ("HF_TOKEN", "HUGGINGFACE_API_KEY"),
        "bedrock": ("AWS_BEARER_TOKEN_BEDROCK",),
        "sagemaker": (),
        "text_completion_openai": ("OPENAI_API_KEY",),
        "cohere": ("COHERE_API_KEY", "CO_API_KEY"),
    }

    @classmethod
    def _provider_has_direct_llm_key(
        cls, provider: str, effective_map: Dict[str, str]
    ) -> bool:
        """Whether a direct env provider has a genuine provider-level LLM key.

        Only singular provider keys count — the confirmed names above, or the
        conventional ``<PROVIDER>_API_KEY`` singleton for providers without
        an entry. Plural keys such as ``MINIMAX_API_KEYS`` belong to search
        and never qualify. Lookup is presence-sensitive: a key present in
        ``effective_map`` — including a deliberately cleared proposal — wins
        over the process fallback, and separator-only values count as empty
        via the shared single-key rule. Process-only values are read through
        a targeted ``os.getenv`` fallback and never exposed elsewhere.
        """
        normalized = canonicalize_llm_channel_protocol(provider)
        keys = cls._DIRECT_PROVIDER_CREDENTIAL_ENV.get(
            normalized, (f"{normalized.upper()}_API_KEY",)
        )

        def has_key(key: str) -> bool:
            value = effective_map[key] if key in effective_map else os.getenv(key)
            return bool(llm_channel_effective_api_keys(None, value))

        if any(has_key(key) for key in keys):
            return True
        return normalized in {"bedrock", "sagemaker"} and all(
            has_key(key) for key in cls._AWS_STATIC_CREDENTIAL_ENV
        )

    @staticmethod
    def _direct_model_available(
        model: str, declared_unavailable: Set[str], effective_map: Dict[str, str]
    ) -> bool:
        """Scoped direct-env exemption for one selected model.

        A direct env provider model passes when it is standalone (not declared
        by an enabled channel that is missing credentials), or when the
        provider has a genuine provider-level LLM key. Models declared by an
        uncredentialed enabled channel fail so diagnostics surface them.
        """
        if not _uses_direct_env_provider(model):
            return False
        if model not in declared_unavailable:
            return True
        return SystemConfigService._provider_has_direct_llm_key(
            _get_litellm_provider(model), effective_map
        )

    @staticmethod
    def _has_runtime_source_for_model(
        model: str,
        effective_map: Dict[str, str],
        declared_unavailable: Set[str],
    ) -> bool:
        """Whether the selected model still has a backing runtime source."""
        if not model:
            return True
        if _uses_direct_env_provider(model):
            return SystemConfigService._direct_model_available(
                model, declared_unavailable, effective_map
            )
        provider = _get_litellm_provider(model)
        return SystemConfigService._has_legacy_key_for_provider(provider, effective_map)

    @staticmethod
    def _validate_llm_runtime_selection(
        effective_map: Dict[str, str],
    ) -> List[Dict[str, Any]]:
        """Validate selected primary/fallback/vision models against configured channels."""
        issues: List[Dict[str, Any]] = []

        _source, available_models, declared_unavailable = (
            SystemConfigService._resolve_llm_settings_models(effective_map)
        )
        available_model_set = set(available_models)
        if not available_model_set:
            raw_channels = (effective_map.get("LLM_CHANNELS") or "").strip()
            if not raw_channels:
                return issues

            configured_agent_model_raw = (
                effective_map.get("AGENT_LITELLM_MODEL") or ""
            ).strip()
            configured_agent_model = normalize_agent_litellm_model(
                configured_agent_model_raw,
                configured_models=available_model_set,
            )
            primary_model = (effective_map.get("LITELLM_MODEL") or "").strip()
            if primary_model and not SystemConfigService._has_runtime_source_for_model(
                primary_model, effective_map, declared_unavailable
            ):
                issues.append(
                    {
                        "key": "LITELLM_MODEL",
                        "code": "missing_runtime_source",
                        "message": (
                            "A primary model is selected, but no usable runtime source was found. "
                            "Enable at least one channel with available models, or provide the "
                            "matching provider API key so the model can be resolved."
                        ),
                        "severity": "error",
                        "expected": "enabled channel model or matching legacy API key",
                        "actual": primary_model,
                    }
                )

            if (
                configured_agent_model_raw
                and configured_agent_model
                and not SystemConfigService._has_runtime_source_for_model(
                    configured_agent_model,
                    effective_map,
                    declared_unavailable,
                )
            ):
                issues.append(
                    {
                        "key": "AGENT_LITELLM_MODEL",
                        "code": "missing_runtime_source",
                        "message": (
                            "An Agent primary model is selected, but no usable runtime source was found. "
                            "Enable at least one channel with available models, or provide the "
                            "matching provider API key so the model can be resolved."
                        ),
                        "severity": "error",
                        "expected": "enabled channel model or matching legacy API key",
                        "actual": configured_agent_model,
                    }
                )

            fallback_models = [
                model.strip()
                for model in (effective_map.get("LITELLM_FALLBACK_MODELS") or "").split(
                    ","
                )
                if model.strip()
            ]
            invalid_fallbacks = [
                model
                for model in fallback_models
                if not SystemConfigService._has_runtime_source_for_model(
                    model, effective_map, declared_unavailable
                )
            ]
            if invalid_fallbacks:
                issues.append(
                    {
                        "key": "LITELLM_FALLBACK_MODELS",
                        "code": "missing_runtime_source",
                        "message": (
                            "Some fallback models do not have an enabled channel "
                            "or matching API key available"
                        ),
                        "severity": "error",
                        "expected": "enabled channel models or matching legacy API keys",
                        "actual": ", ".join(invalid_fallbacks[:3]),
                    }
                )

            vision_model = (effective_map.get("VISION_MODEL") or "").strip()
            if vision_model and not SystemConfigService._has_runtime_source_for_model(
                vision_model, effective_map, declared_unavailable
            ):
                issues.append(
                    {
                        "key": "VISION_MODEL",
                        "code": "missing_runtime_source",
                        "message": (
                            "A Vision model is selected, but there is no enabled channel "
                            "or matching API key available for it"
                        ),
                        "severity": "warning",
                        "expected": "enabled channel model or matching legacy API key",
                        "actual": vision_model,
                    }
                )

            return issues

        primary_model = (effective_map.get("LITELLM_MODEL") or "").strip()
        if (
            primary_model
            and primary_model not in available_model_set
            and not SystemConfigService._direct_model_available(
                primary_model, declared_unavailable, effective_map
            )
        ):
            issues.append(
                {
                    "key": "LITELLM_MODEL",
                    "code": "unknown_model",
                    "message": (
                        "The selected primary model is not declared by the current enabled channels "
                        "or advanced model routing config. "
                        f"Available models: {', '.join(available_models[:6])}"
                    ),
                    "severity": "error",
                    "expected": "one configured channel model",
                    "actual": primary_model,
                }
            )

        configured_agent_model_raw = (
            effective_map.get("AGENT_LITELLM_MODEL") or ""
        ).strip()
        configured_agent_model = normalize_agent_litellm_model(
            configured_agent_model_raw,
            configured_models=available_model_set,
        )
        if (
            configured_agent_model_raw
            and configured_agent_model
            and configured_agent_model not in available_model_set
            and not SystemConfigService._direct_model_available(
                configured_agent_model, declared_unavailable, effective_map
            )
        ):
            issues.append(
                {
                    "key": "AGENT_LITELLM_MODEL",
                    "code": "unknown_model",
                    "message": (
                        "The selected Agent primary model is not declared by the current enabled channels "
                        "or advanced model routing config. "
                        f"Available models: {', '.join(available_models[:6])}"
                    ),
                    "severity": "error",
                    "expected": "one configured channel model",
                    "actual": configured_agent_model,
                }
            )

        fallback_models = [
            model.strip()
            for model in (effective_map.get("LITELLM_FALLBACK_MODELS") or "").split(",")
            if model.strip()
        ]
        invalid_fallbacks = [
            model
            for model in fallback_models
            if model not in available_model_set
            and not SystemConfigService._direct_model_available(
                model, declared_unavailable, effective_map
            )
        ]
        if invalid_fallbacks:
            issues.append(
                {
                    "key": "LITELLM_FALLBACK_MODELS",
                    "code": "unknown_model",
                    "message": (
                        "Fallback models include entries that are not declared by the current enabled channels "
                        "or advanced model routing config"
                    ),
                    "severity": "error",
                    "expected": ",".join(available_models[:6]),
                    "actual": ", ".join(invalid_fallbacks[:3]),
                }
            )

        vision_model = (effective_map.get("VISION_MODEL") or "").strip()
        if (
            vision_model
            and vision_model not in available_model_set
            and not SystemConfigService._direct_model_available(
                vision_model, declared_unavailable, effective_map
            )
        ):
            issues.append(
                {
                    "key": "VISION_MODEL",
                    "code": "unknown_model",
                    "message": (
                        "The selected Vision model is not declared by the current enabled channels "
                        "or advanced model routing config"
                    ),
                    "severity": "warning",
                    "expected": ",".join(available_models[:6]),
                    "actual": vision_model,
                }
            )

        return issues

    @staticmethod
    def _validate_llm_channel_definition(
        *,
        channel_name: str,
        protocol_value: str,
        base_url_value: str,
        api_key_value: str,
        model_values: Sequence[str],
        enabled: bool,
        field_prefix: str,
        require_complete: bool,
    ) -> List[Dict[str, Any]]:
        """Validate one normalized LLM channel definition."""
        if not require_complete:
            return []

        issues, resolved_protocol = (
            SystemConfigService._validate_llm_channel_connection(
                channel_name=channel_name,
                protocol_value=protocol_value,
                base_url_value=base_url_value,
                api_key_value=api_key_value,
                model_values=model_values,
                field_prefix=field_prefix,
                require_base_url=False,
            )
        )
        models_key = (
            f"{field_prefix}_MODELS" if field_prefix != "test_channel" else "models"
        )

        if not model_values:
            issues.append(
                {
                    "key": models_key,
                    "code": "missing_models",
                    "message": f"LLM channel '{channel_name}' requires at least one model",
                    "severity": "error",
                    "expected": "comma-separated model list",
                    "actual": "",
                }
            )
        elif not resolved_protocol:
            unresolved = [model for model in model_values if "/" not in model]
            if unresolved:
                issues.append(
                    {
                        "key": models_key,
                        "code": "missing_protocol",
                        "message": (
                            f"LLM channel '{channel_name}' uses bare model names. "
                            "Set PROTOCOL or add provider/model prefixes."
                        ),
                        "severity": "error",
                        "expected": "protocol or provider/model",
                        "actual": ", ".join(unresolved[:3]),
                    }
                )

        return issues

    @staticmethod
    def _validate_llm_channel_connection(
        *,
        channel_name: str,
        protocol_value: str,
        base_url_value: str,
        api_key_value: str,
        model_values: Sequence[str] = (),
        field_prefix: str,
        require_base_url: bool,
    ) -> Tuple[List[Dict[str, Any]], str]:
        """Validate connection-level fields shared by test and discovery flows."""
        issues: List[Dict[str, Any]] = []
        protocol_key = (
            f"{field_prefix}_PROTOCOL" if field_prefix != "test_channel" else "protocol"
        )
        base_url_key = (
            f"{field_prefix}_BASE_URL" if field_prefix != "test_channel" else "base_url"
        )
        api_key_key = (
            f"{field_prefix}_API_KEY" if field_prefix != "test_channel" else "api_key"
        )

        normalized_protocol = canonicalize_llm_channel_protocol(protocol_value)
        if (
            normalized_protocol
            and normalized_protocol not in SUPPORTED_LLM_CHANNEL_PROTOCOLS
        ):
            issues.append(
                {
                    "key": protocol_key,
                    "code": "invalid_protocol",
                    "message": (
                        f"Unsupported LLM channel protocol '{protocol_value}'. "
                        f"Supported: {', '.join(SUPPORTED_LLM_CHANNEL_PROTOCOLS)}"
                    ),
                    "severity": "error",
                    "expected": ",".join(SUPPORTED_LLM_CHANNEL_PROTOCOLS),
                    "actual": protocol_value,
                }
            )

        if require_base_url and not base_url_value.strip():
            issues.append(
                {
                    "key": base_url_key,
                    "code": "missing_base_url",
                    "message": f"LLM channel '{channel_name}' requires a base URL to discover models",
                    "severity": "error",
                    "expected": "http(s)://host/v1",
                    "actual": "",
                }
            )
        elif base_url_value and not SystemConfigService._is_valid_llm_base_url(
            base_url_value
        ):
            issues.append(
                {
                    "key": base_url_key,
                    "code": "invalid_url",
                    "message": "LLM channel base URL must be a valid absolute URL",
                    "severity": "error",
                    "expected": "http(s)://host",
                    "actual": base_url_value,
                }
            )
        elif base_url_value and not SystemConfigService._is_safe_base_url(
            base_url_value
        ):
            issues.append(
                {
                    "key": base_url_key,
                    "code": "ssrf_blocked",
                    "message": "LLM channel base URL points to a restricted address (cloud metadata services are not allowed)",
                    "severity": "error",
                    "expected": "publicly reachable or local LLM endpoint",
                    "actual": base_url_value,
                }
            )

        resolved_protocol = resolve_llm_channel_protocol(
            protocol_value,
            base_url=base_url_value,
            models=list(model_values) if model_values else None,
            channel_name=channel_name,
        )
        # Validate parsed key segments so that inputs like "," or " , " are
        # treated as empty (they produce zero usable keys after split+strip).
        _parsed_api_keys = [
            seg.strip() for seg in api_key_value.split(",") if seg.strip()
        ]
        if not _parsed_api_keys and not channel_allows_empty_api_key(
            resolved_protocol, base_url_value
        ):
            issues.append(
                {
                    "key": api_key_key,
                    "code": "missing_api_key",
                    "message": f"LLM channel '{channel_name}' requires an API key",
                    "severity": "error",
                    "expected": "non-empty API key",
                    "actual": api_key_value,
                }
            )
        return issues, resolved_protocol
