# -*- coding: utf-8 -*-
"""
===================================
History Query Service Layer
===================================

Responsibilities:
1. Encapsulate history record query logic
2. Provide pagination and filtering functionality
3. Generate detailed reports in Markdown format
"""

from __future__ import annotations
import base64
import hashlib
import json
import logging
import re
import math
import time as time_module
from datetime import date, datetime, time, timedelta
from typing import Optional, Dict, Any, List, Tuple, TYPE_CHECKING, Union

from sqlalchemy.exc import SQLAlchemyError

from src.config import get_config, resolve_news_window_days
from src.report_language import (
    get_bias_status_emoji,
    get_localized_stock_name,
    get_report_labels,
    get_signal_level,
    get_chip_unavailable_reason,
    is_chip_structure_unavailable,
    localize_bias_status,
    localize_chip_health,
    localize_operation_advice,
    localize_trend_prediction,
    normalize_report_language,
)
from src.storage import DatabaseManager
from src.services.run_diagnostics import build_run_diagnostic_summary
from src.services.report_input_status import (
    NEWS_EVIDENCE_CLASS_ADOPTED,
    NEWS_EVIDENCE_CLASS_SUPPLEMENT,
    NEWS_EVIDENCE_CLASS_UNKNOWN,
    NEWS_EVIDENCE_STATUS_FROZEN,
    NEWS_EVIDENCE_STATUS_UNKNOWN,
    news_content_fingerprint,
    news_status_line_for_result,
    parse_report_run_metadata,
    public_news_url,
    render_adopted_quote_provenance_text,
)
from src.market_phase_summary import extract_market_phase_summary
from src.daily_market_context_guardrail import project_guardrail_readback
from src.services.score_reanchor import (
    project_investment_conclusion_readback,
    project_reanchored_summary,
    reanchor_log_from_raw_result,
)
from src.schemas.decision_action import build_action_fields
from src.utils.sniper_points import find_sniper_points
from src.utils.data_processing import (
    extract_realtime_detail_fields,
    normalize_model_used,
    parse_json_field,
)
from typing import cast  # added by mypy_codemod

if TYPE_CHECKING:
    from src.analyzer import AnalysisResult

logger = logging.getLogger(__name__)


class MarkdownReportGenerationError(Exception):
    """Exception raised when Markdown report generation fails due to internal errors."""

    def __init__(self, message: str, record_id: Optional[str] = None):
        self.message = message
        self.record_id = record_id
        super().__init__(self.message)


class HistoryCursorError(ValueError):
    """issue #176：首页快照分页游标无法解码（协议损坏）。

    过期与筛选不匹配不算错误——那是正常生命周期，返回 snapshot_expired；
    只有服务端从未发出过的畸形 token 才按 400 拒绝。新参数 report_day
    由 API 层 Pydantic 严格校验（422），不走本异常。
    """


# issue #176：首页“普通报告”集合。ReportType 枚举为 simple/full/brief
# （detailed 为旧版完整报告的存量值，ReportType.from_str 已映射 full），
# 大盘复盘 market_review 与其他类型均不属于普通个股报告。
NORMAL_REPORT_TYPES: Tuple[str, ...] = ("simple", "full", "brief", "detailed")

# 快照游标版本与有效期。TTL 从首页第一页快照创建时刻起算，翻页链传递
# 原始签发时刻；过期后由服务端显式标记 snapshot_expired，客户端重开第一页。
# v2：排序键为整型微秒 sort_us，同刻由 record_id 决胜，与存储 ORDER BY
# 完全同一口径（跨宿主同刻并列不再产生幽灵游标）。
_HISTORY_CURSOR_VERSION = "v2"
SNAPSHOT_CURSOR_TTL_SECONDS = 30 * 60

# SQLite INTEGER 有符号 64 位绑定边界；越界值会在参数绑定时抛
# sqlite3.OverflowError 被端点误报成 500，协议损坏必须在此先拒（400）。
_SQLITE_INT64_MAX = 2**63 - 1


_HISTORY_TIME_EPOCH = datetime(1970, 1, 1)


def project_supply_chain_readback(db: DatabaseManager, code: str, value: Any, raw_result: Any) -> Any:
    """隔离旧错配附件，保留摘要和原字段类型。仅处理本次读取的副本。"""
    def checked(original: Any) -> Any:
        data = parse_json_field(original)
        if not isinstance(data, dict):
            return original
        rid = data.get("report_id")
        if not (rid or data.get("report_url") or data.get("report_status") == "ready"):
            return original
        try:
            report = db.get_supply_chain_report(rid) if isinstance(rid, str) and rid else None
        except SQLAlchemyError as exc:
            logger.warning("产业链附件查询失败，保留主报告：%s", type(exc).__name__)
            report = None
        if (report is not None and report.can_attach_to_stock(code)
                and data.get("report_url", report.md_path) == report.md_path):
            return original
        data = data.copy()
        for key in ("report_url", "report_id", "report_generated_at"):
            data.pop(key, None)
        data["report_status"] = "unavailable"
        if isinstance(data.get("data_sources"), list):
            data["data_sources"] = [source for source in data["data_sources"] if source != "serenity"]
        return json.dumps(data, ensure_ascii=False) if isinstance(original, str) else data

    if isinstance(raw_result, dict) and "supply_chain" in raw_result:
        raw_result["supply_chain"] = checked(raw_result["supply_chain"])
    return checked(value)


def history_cursor_boundary(record: Any) -> int:
    """从记录投影快照排序键（整型微秒）。

    与 ``DatabaseManager._analysis_history_snapshot_key`` 完全同一公式
    （UTC 语义解释 naive 存储值 + 定点微秒）：已知时刻记录取真实瞬时
    （跨宿主一致），旧记录按原值参与、时区来源未知。同键由 id 决胜。
    """
    anchor = record.created_at_utc or record.created_at
    if anchor is None:
        return 0
    delta = anchor - _HISTORY_TIME_EPOCH
    return int(
        (delta.days * 86400 + delta.seconds) * 1_000_000 + anchor.microsecond
    )


def _history_filter_fingerprint(
    *,
    stock_code: Optional[Union[str, List[str]]],
    report_type: Optional[str],
    normal_only: bool,
    report_day: Optional[str],
    start_date: Optional[str],
    end_date: Optional[str],
) -> str:
    """把快照绑定的筛选条件压缩成指纹，翻页链参数漂移时显式失效。"""
    codes = (
        ",".join(sorted(stock_code))
        if isinstance(stock_code, list)
        else (stock_code or "")
    )
    material = "|".join(
        [
            codes,
            report_type or "",
            "normal" if normal_only else "",
            report_day or "",
            start_date or "",
            end_date or "",
        ]
    )
    return hashlib.sha1(material.encode("utf-8")).hexdigest()


def encode_history_cursor(
    *,
    sort_us: int,
    record_id: int,
    watermark: int,
    fingerprint: str,
    issued_at: float,
) -> str:
    """编码首页快照续页游标（不透明 token）。

    排序键为整型微秒（与存储 ORDER BY 同式），水位自包含下发：续页一律
    以游标内嵌水位为准，客户端参数不可覆写，避免水位漂移放行回填行
    （issue #176 快照语义）。
    """
    payload = "|".join(
        [
            _HISTORY_CURSOR_VERSION,
            str(int(sort_us)),
            str(int(record_id)),
            str(int(watermark)),
            fingerprint,
            str(int(issued_at)),
        ]
    )
    return base64.urlsafe_b64encode(payload.encode("utf-8")).decode("ascii")


def decode_history_cursor(cursor: str) -> Dict[str, Any]:
    """解码快照游标；畸形 token 抛 ``HistoryCursorError``。

    只接受服务端下发形状：严格 URL-safe Base64（解码后按原字节重编码必须
    逐字节一致，拒收替代填充/多余位的宽松解码）+ 规范十进制整数字段
    （``encode_history_cursor`` 只发 ``str(int(x))``，拒收 ``+5``、前导零、
    下划线分隔与浮点 issued_at）。record_id/watermark 在 SQL 绑定前限制
    在 SQLite 有符号 64 位范围内，越界协议损坏按 400 拒绝而非误报 500。
    这是客户端分页协议校验，不做签名/鉴权类基础设施。
    """
    try:
        token = cursor.encode("ascii")
        raw = base64.urlsafe_b64decode(token).decode("utf-8")
    except Exception as exc:
        raise HistoryCursorError("cursor 无法解码") from exc
    if base64.urlsafe_b64encode(raw.encode("utf-8")) != token:
        raise HistoryCursorError("cursor 编码不合规")
    parts = raw.split("|")
    if len(parts) != 6 or parts[0] != _HISTORY_CURSOR_VERSION:
        raise HistoryCursorError("cursor 版本或结构不识别")
    try:
        sort_us = int(parts[1])
        record_id = int(parts[2])
        watermark = int(parts[3])
        issued_at = int(parts[5])
    except ValueError as exc:
        raise HistoryCursorError("cursor 字段损坏") from exc
    if (
        str(sort_us) != parts[1]
        or str(record_id) != parts[2]
        or str(watermark) != parts[3]
        or str(issued_at) != parts[5]
    ):
        raise HistoryCursorError("cursor 字段损坏")
    if record_id < 0 or watermark < 0 or issued_at < 0:
        raise HistoryCursorError("cursor 字段取值非法")
    if (
        record_id > _SQLITE_INT64_MAX
        or watermark > _SQLITE_INT64_MAX
        or issued_at > _SQLITE_INT64_MAX
    ):
        # 签发时刻同样封顶：规范整数 10**309 会在 TTL 减法转 float 时
        # OverflowError 被端点误报成 500。
        raise HistoryCursorError("cursor 字段取值超出可绑定范围")
    if abs(sort_us) > 99_999_999_999_999_999:
        raise HistoryCursorError("cursor 时间键取值非法")
    if not re.fullmatch(r"[0-9a-f]{40}", parts[4]):
        raise HistoryCursorError("cursor 筛选指纹非法")
    return {
        "sort_us": sort_us,
        "record_id": record_id,
        "watermark": watermark,
        "fingerprint": parts[4],
        "issued_at": issued_at,
    }


class HistoryService:
    """
    History Query Service

    Encapsulates query logic for historical analysis records.
    """

    def __init__(self, db_manager: Optional[DatabaseManager] = None):
        """
        Initialize the history query service.

        Args:
            db_manager: Database manager (optional, defaults to singleton instance)
        """
        self.db = db_manager or DatabaseManager.get_instance()

    @staticmethod
    def _history_code_filter_candidates(stock_code: Union[str, List[str]]) -> List[str]:
        raw_code = ""
        if isinstance(stock_code, list):
            raw_code = str(stock_code[0] if stock_code else "").strip()
        else:
            raw_code = str(stock_code or "").strip()
        if not raw_code:
            return []

        candidates: List[str] = []

        def add(candidate: str) -> None:
            candidate = str(candidate or "").strip().upper()
            if candidate and candidate not in candidates:
                candidates.append(candidate)

        try:
            from data_provider.base import (
                canonical_stock_code,
                is_bse_code,
                normalize_stock_code,
            )

            raw_canonical = canonical_stock_code(raw_code)
            normalized = canonical_stock_code(normalize_stock_code(raw_canonical))
        except Exception:
            add(raw_code)
            return candidates

        def add_hk_variants(digits: str) -> None:
            if not digits or not digits.isdigit():
                return

            normalized_digits = digits.zfill(5)
            add(f"HK{normalized_digits}")
            add(f"{normalized_digits}.HK")

            unpadded_digits = digits.lstrip("0")
            if unpadded_digits:
                add(f"{unpadded_digits}.HK")

        add(raw_canonical)
        add(normalized)

        if normalized.startswith("HK") and normalized[2:].isdigit():
            add_hk_variants(normalized[2:])
        elif normalized.isdigit() and len(normalized) == 5:
            add_hk_variants(normalized)
        elif normalized.isdigit() and len(normalized) == 6:
            exchange = None
            if is_bse_code(normalized):
                exchange = "BJ"
            elif normalized.startswith(("5", "6", "9")):
                exchange = "SH"
            elif normalized.startswith(("0", "1", "2", "3")):
                exchange = "SZ"

            if exchange:
                add(f"{normalized}.{exchange}")
                add(f"{exchange}{normalized}")
                if exchange == "SH":
                    add(f"{normalized}.SS")
                    add(f"SS{normalized}")

        return candidates

    def get_history_list(
        self,
        stock_code: Optional[Union[str, List[str]]] = None,
        report_type: Optional[str] = None,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        page: int = 1,
        limit: int = 20,
        *,
        normal_only: bool = False,
        report_day: Optional[date] = None,
        cursor: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Get history analysis list.

        Args:
            stock_code: Stock code filter
            report_type: Report type filter
            start_date: Start date (YYYY-MM-DD)
            end_date: End date (YYYY-MM-DD)
            page: Page number
            limit: Items per page
            normal_only: issue #176 首页普通报告过滤（simple/full/brief/legacy
                detailed）；快照分页机制（水位/游标/失效）仅作用于该路径，
                旧偏移调用方契约不变（响应附加字段为 null）
            report_day: Asia/Shanghai 归档日筛选；API 层按 Pydantic date
                严格校验（非法 422），旧 start/end 保持宽松解析
            cursor: 快照续页游标（自包含水位）；给定时忽略 page 走 keyset

        Returns:
            Dictionary containing total count, items, and snapshot fields
            (watermark / next_cursor / snapshot_expired, issue #176)
        """
        try:
            if stock_code:
                # _history_code_filter_candidates returns 所有 stock_code 变体
                # (.SH/.SS/无后缀/HK 前缀/补 0 等同一只股票的多写法)。
                # 测试契约（tests/test_analysis_history.py）：用任一写法查询
                # 应返回**全部变体**的所有历史记录，因此传入 list 走 IN 查询。
                candidates: List[str] = self._history_code_filter_candidates(stock_code)
                if candidates:
                    if len(candidates) > 1:
                        stock_code = candidates  # 触发 IN 查询
                    else:
                        stock_code = candidates[0]

            # Parse date parameters
            start_dt = None
            end_dt = None

            if start_date:
                try:
                    start_dt = datetime.strptime(start_date, "%Y-%m-%d").date()
                except ValueError:
                    logger.warning(f"无效的 start_date 格式: {start_date}")

            if end_date:
                try:
                    end_dt = datetime.strptime(end_date, "%Y-%m-%d").date()
                except ValueError:
                    logger.warning(f"无效的 end_date 格式: {end_date}")

            report_types = NORMAL_REPORT_TYPES if normal_only else None
            report_day_text = report_day.isoformat() if report_day else None

            # 快照机制只服务首页（normal_only）路径：旧偏移调用方不做水位
            # 查询、不产游标，响应附加字段保持 null（R1 收敛）。
            keyset = None
            issued_at = time_module.time()
            effective_watermark = None
            fingerprint = ""
            snapshot_mode = bool(normal_only)
            if snapshot_mode:
                fingerprint = _history_filter_fingerprint(
                    stock_code=stock_code,
                    report_type=report_type,
                    normal_only=normal_only,
                    report_day=report_day_text,
                    start_date=start_date,
                    end_date=end_date,
                )
                if cursor:
                    # 解码自包含游标（内嵌权威水位），绑定筛选指纹与有效期；
                    # 过期或筛选漂移显式失效（snapshot_expired），畸形 token
                    # 按 HistoryCursorError 上抛由端点返回 400。
                    decoded = decode_history_cursor(cursor)
                    if decoded["fingerprint"] != fingerprint:
                        return self._expired_history_snapshot()
                    if (
                        time_module.time() - decoded["issued_at"]
                        > SNAPSHOT_CURSOR_TTL_SECONDS
                    ):
                        return self._expired_history_snapshot()
                    keyset = (decoded["sort_us"], decoded["record_id"])
                    # 水位以游标内嵌值为准，客户端参数不可覆写（防漂移）。
                    effective_watermark = decoded["watermark"]
                    issued_at = decoded["issued_at"]
                else:
                    # 首页第一页固定快照水位：翻页期间的新写入 id 大于水位，
                    # 不混入未完成的页链。
                    effective_watermark = self.db.get_analysis_history_max_id(
                        code=stock_code,
                        report_type=report_type,
                        report_types=report_types,
                        start_date=start_dt,
                        end_date=end_dt,
                        report_day=report_day,
                    )

            # Calculate offset（keyset 续页时忽略 page 偏移）
            offset = 0 if keyset is not None else (page - 1) * limit

            # 快照路径多取一条做精确 has_more 探测：恰好取尽的结果不再发
            # 游标，避免客户端一次幻影 load-more。
            fetch_limit = limit + 1 if snapshot_mode else limit
            records, total = self.db.get_analysis_history_paginated(
                code=stock_code,
                report_type=report_type,
                start_date=start_dt,
                end_date=end_dt,
                offset=offset,
                limit=fetch_limit,
                report_types=report_types,
                report_day=report_day,
                max_id=effective_watermark,
                keyset=keyset,
                snapshot_order=snapshot_mode,
            )
            has_more = snapshot_mode and len(records) > limit
            if has_more:
                records = records[:limit]

            # Convert to response format
            items = []
            for record in records:
                items.append(self._record_to_list_item_dict(record))

            # 续页游标（仅快照路径）：确有后续行才发；键投影与存储排序/
            # 比较完全同一口径（整型微秒键 + id 决胜），自包含权威水位。
            next_cursor = None
            if has_more:
                next_cursor = encode_history_cursor(
                    sort_us=history_cursor_boundary(records[-1]),
                    record_id=int(records[-1].id or 0),
                    watermark=int(effective_watermark or 0),
                    fingerprint=fingerprint,
                    issued_at=issued_at,
                )

            return {
                "total": total,
                "items": items,
                "watermark": effective_watermark,
                "next_cursor": next_cursor,
                "snapshot_expired": False,
            }

        except HistoryCursorError:
            raise
        except Exception as e:
            if normal_only:
                # 首页路径的读失败必须与真实空列表可区分（R1）：上抛由
                # 端点按既有脱敏 500 契约返回。
                raise
            logger.error(f"查询历史列表失败: {e}", exc_info=True)
            return {"total": 0, "items": []}

    @staticmethod
    def _expired_history_snapshot() -> Dict[str, Any]:
        """issue #176：快照过期/筛选漂移的显式失效响应。

        与“成功空列表”不同：items 恒为空且不携带任何续页游标，客户端
        应丢弃旧快照重新拉取第一页。
        """
        return {
            "total": 0,
            "items": [],
            "watermark": None,
            "next_cursor": None,
            "snapshot_expired": True,
        }

    @staticmethod
    def _safe_float(value: Any) -> Optional[float]:
        if value is None:
            return None
        try:
            if isinstance(value, str):
                value = value.strip().replace("%", "")
                if not value:
                    return None
            parsed = float(value)
            # NaN 与 ±inf 都不是测量结果（issue #170）：None 让上层继续找
            # 后续有限候选，不把无定义值暴露给 API。
            return parsed if math.isfinite(parsed) else None
        except (TypeError, ValueError, OverflowError):
            return None

    def _extract_history_market_fields(
        self, context_snapshot: Any
    ) -> Dict[str, Optional[float]]:
        snapshot_obj = parse_json_field(context_snapshot)
        realtime_fields = extract_realtime_detail_fields(snapshot_obj)

        def _first_finite(*values: Any) -> Optional[float]:
            """取首个可测量候选：非有限值（inf 等）不占用名额，
            让后续有限候选生效（issue #170）。"""
            for value in values:
                parsed = self._safe_float(value)
                if parsed is not None:
                    return parsed
            return None

        volume_ratio = None
        turnover_rate = None
        if isinstance(snapshot_obj, dict):
            enhanced = snapshot_obj.get("enhanced_context")
            realtime = enhanced.get("realtime") if isinstance(enhanced, dict) else None
            quote_raw = snapshot_obj.get("realtime_quote_raw")
            quote = snapshot_obj.get("realtime_quote")
            for source in (realtime, quote_raw, quote):
                if not isinstance(source, dict):
                    continue
                if volume_ratio is None:
                    volume_ratio = _first_finite(
                        source.get("volume_ratio"),
                        source.get("volumeRatio"),
                    )
                if turnover_rate is None:
                    turnover_rate = _first_finite(
                        source.get("turnover_rate"),
                        source.get("turnoverRate"),
                        source.get("turnover"),
                    )

        return {
            "current_price": self._safe_float(realtime_fields.get("current_price")),
            "change_pct": self._safe_float(realtime_fields.get("change_pct")),
            "volume_ratio": self._safe_float(volume_ratio),
            "turnover_rate": self._safe_float(turnover_rate),
        }

    def _project_guarded_raw_result(self, raw_result: Any) -> Optional[int]:
        """Project a legacy guarded raw_result in-memory (issue #172).

        Returns the canonical score when the guarded projection applied so the
        visible rows can use it instead of the stale ORM column; the stored
        SQLite row is never rewritten.
        """
        if isinstance(raw_result, dict):
            return project_guardrail_readback(raw_result)
        return None

    def _record_to_list_item_dict(self, record) -> Dict[str, Any]:
        raw_result = parse_json_field(getattr(record, "raw_result", None))
        projected_score = self._project_guarded_raw_result(raw_result)
        model_used = (
            raw_result.get("model_used") if isinstance(raw_result, dict) else None
        )
        market_fields = self._extract_history_market_fields(
            getattr(record, "context_snapshot", None)
        )
        market_phase_summary = extract_market_phase_summary(
            getattr(record, "context_snapshot", None)
        )
        action_fields = self._decision_action_fields_for_record(record, raw_result)

        return {
            "id": record.id,
            "query_id": record.query_id,
            "stock_code": record.code,
            "stock_name": record.name,
            "report_type": record.report_type,
            "trend_prediction": record.trend_prediction,
            # PR #189: 存档老行的旧算式摘要按再锚定审计日志投影为权威解释，
            # 仅内存投影，不回写 SQLite 行。
            "analysis_summary": project_reanchored_summary(
                record.analysis_summary,
                reanchor_log_from_raw_result(raw_result),
            ),
            "sentiment_score": (
                projected_score
                if projected_score is not None
                else record.sentiment_score
            ),
            "operation_advice": record.operation_advice,
            "action": action_fields["action"],
            "action_label": action_fields["action_label"],
            "model_used": normalize_model_used(model_used),
            "created_at": record.created_at.isoformat() if record.created_at else None,
            # issue #176：时区可证 UTC 锚点；旧记录为 None。前端对新记录
            # 按 Asia/Shanghai 渲染卡片时间，旧记录保持原 naive 日期。
            "created_at_utc": (
                record.created_at_utc.isoformat() if record.created_at_utc else None
            ),
            # Asia/Shanghai 归档日；旧记录为 None（时区未知）。
            "report_day": (
                record.report_day.isoformat() if record.report_day else None
            ),
            "market_phase_summary": market_phase_summary,
            **market_fields,
        }

    def _resolve_record(
        self,
        record_id: str,
        *,
        code: Optional[str] = None,
        report_type: Optional[str] = None,
    ):
        """
        Resolve a record_id parameter to an AnalysisHistory object.

        Numeric values resolve strictly against the integer primary key and
        never fall back to a query_id string lookup — a deleted record must
        stay 404 even when another report's legacy query_id collides with
        the number (issue #175). Non-numeric values keep the legacy
        query_id entry point. Only the int() conversion is guarded; ORM
        load failures (e.g. corrupt rows) propagate so callers surface a
        sanitized 500 instead of a fake 404.

        Args:
            record_id: integer PK (as string) or query_id string

        Returns:
            AnalysisHistory object or None

        Raises:
            Exception: storage failures propagate.
        """
        try:
            int_id = int(record_id)
        except (ValueError, TypeError):
            int_id = None
        if int_id is not None:
            return self.db.get_analysis_history_by_id(int_id)
        # Non-numeric legacy query_id lookup. Keep the old no-kwargs call for
        # unfiltered paths so existing test doubles and integrations remain compatible.
        if code is None and report_type is None:
            return self.db.get_latest_analysis_by_query_id(record_id)
        return self.db.get_latest_analysis_by_query_id(
            record_id,
            code=code,
            report_type=report_type,
        )

    def resolve_and_get_detail(self, record_id: str) -> Optional[Dict[str, Any]]:
        """
        Resolve record_id (int PK or query_id string) and return history detail.

        Args:
            record_id: integer PK (as string) or query_id string

        Returns:
            Complete analysis report dict, or None
        """
        try:
            record = self._resolve_record(record_id)
            if not record:
                return None
            return self._record_to_detail_dict(record)
        except Exception as e:
            logger.error(
                f"resolve_and_get_detail failed for {record_id}: {e}", exc_info=True
            )
            return None

    def resolve_and_get_news(
        self, record_id: str, limit: int = 20
    ) -> Optional[Dict[str, Any]]:
        """
        Resolve record_id and return news with per-record evidence scoping
        (issue #175).

        Failure modes are distinct on purpose:

        - Record deleted / not found → ``None`` (endpoint maps to 404).
        - Storage read failure → the exception propagates (endpoint maps to
          a sanitized 500); a failed read must not masquerade as empty.
        - Success with zero items → a result dict with an empty item list.

        Evidence scoping:

        - Reports saved with frozen ``adopted_news`` evidence (issue #175)
          read back those exact saved versions (``adopted``), plus bounded
          same-stock supplemental pool rows (``supplement``) inside the
          run's fetch window. Later summary updates on shared URLs show up
          as separate supplement entries and never overwrite saved versions.
        - Legacy records without frozen evidence read the pool scoped to the
          record's own stock (``unknown``); same-batch records of other
          securities sharing the query_id never leak in.

        Args:
            record_id: integer PK (as string) or query_id string
            limit: hard cap on the flat ``items`` list (legacy contract);
                grouped ``adopted_items`` / ``supplement_items`` carry the
                complete classified view within their own bounds.

        Returns:
            ``{"evidence_status": "frozen"|"unknown", "items": [...]}``
            (frozen records additionally carry ``adopted_items`` /
            ``supplement_items``), or ``None`` when the record does not
            exist.
        """
        record = self._resolve_record(record_id)
        if not record:
            logger.warning(
                f"resolve_and_get_news: record not found for {record_id}"
            )
            return None

        run_metadata = parse_report_run_metadata(
            getattr(record, "run_metadata", None)
        )
        adopted = (
            run_metadata.get("adopted_news") if isinstance(run_metadata, dict) else None
        )
        if adopted is None:
            # 旧记录：归属无法证明，池读取与兜底都锚定已解析记录本身
            items = self.get_news_intel(
                query_id=record.query_id or "",
                limit=limit,
                code=record.code,
                record=record,
            )
            return {"evidence_status": NEWS_EVIDENCE_STATUS_UNKNOWN, "items": items}

        # 排除集合覆盖全部 adopted 版本（在 limit 截断之前构建）：
        # 指纹在完整（未展示截断）内容上计算，末尾不同的真更正与日期变化
        # 都是新版本；旧投影无指纹时回退前缀键。
        adopted_fingerprints: set[str] = set()
        adopted_version_keys: set[tuple[str, str, str, str]] = set()
        for item in adopted:
            fingerprint = item.get("fingerprint")
            if fingerprint:
                adopted_fingerprints.add(fingerprint)
            else:
                adopted_version_keys.add(
                    (
                        public_news_url(item.get("url")),
                        (item.get("title") or "").strip(),
                        (item.get("snippet") or "").strip()[:200],
                        (item.get("source") or "").strip(),
                    )
                )
        adopted_items = [
            {**item, "evidence_class": NEWS_EVIDENCE_CLASS_ADOPTED}
            for item in adopted[:limit]
        ]

        supplement_items = self._supplement_news_for_record(
            record,
            limit=limit,
            adopted_fingerprints=adopted_fingerprints,
            adopted_version_keys=adopted_version_keys,
        )
        return {
            "evidence_status": NEWS_EVIDENCE_STATUS_FROZEN,
            "items": (adopted_items + supplement_items)[:limit],
            "adopted_items": adopted_items,
            "supplement_items": supplement_items,
        }

    def _supplement_news_for_record(
        self,
        record: Any,
        *,
        limit: int,
        adopted_fingerprints: set[str],
        adopted_version_keys: set[tuple[str, str, str, str]],
    ) -> List[Dict[str, Any]]:
        """冻结记录的补充资讯（issue #175）。

        只从已解析记录的证券有界获取；抓取窗口（报告 ±6h）与发布日期
        窗口都在 SQL 选择前生效，窗外行不挤占 limit（复审反例）。与冻结
        证据完全同版本的行不重复展示，同 URL 的后续改写以独立 supplement
        条目呈现，不覆盖冻结版本。
        """
        if not record.code or not record.created_at:
            return []
        fetched_start, fetched_end, published_start, published_end = (
            self._report_news_window_bounds(record.created_at)
        )
        # overfetch 精确有界（#175 复审收尾）：URL 全局唯一 ⇒ 每条 adopted
        # 至多排除一个池行，候选取 limit + 排除集合大小即可保证去重后仍有
        # limit 条真补充；排除发生在截断之前，同版本行不挤掉真补充。
        exclusion_bound = len(adopted_fingerprints) + len(adopted_version_keys)
        candidates = self.db.get_news_intel_in_window(
            record.code,
            fetched_start=fetched_start,
            fetched_end=fetched_end,
            published_start=published_start,
            published_end=published_end,
            limit=limit + exclusion_bound,
        )
        items: List[Dict[str, Any]] = []
        for item in candidates:
            snippet = (item.snippet or "").strip()
            # 与全部 adopted 版本比对（指纹优先，兼容回退前缀键），再应用 limit
            if self._matches_adopted_version(
                item, adopted_fingerprints, adopted_version_keys
            ):
                continue
            if len(snippet) > 200:
                snippet = f"{snippet[:197]}..."
            items.append(
                {
                    "title": item.title,
                    "snippet": snippet,
                    "url": public_news_url(item.url),
                    "source": (item.source or "").strip() or None,
                    "published_date": (
                        item.published_date.isoformat() if item.published_date else None
                    ),
                    "evidence_class": NEWS_EVIDENCE_CLASS_SUPPLEMENT,
                }
            )
            if len(items) >= limit:
                break
        return items

    def _report_news_window_bounds(
        self, created_at: datetime
    ) -> tuple[datetime, datetime, datetime, datetime]:
        """报告锚点的抓取（±6h）与发布日期窗口（#697 规则的 SQL 边界）。

        发布窗口以报告日为锚（anchor−(window_days−1) 至 anchor+1，含），
        不按 now 截断——23h 前的报告、报告前 2h 抓取的条目仍然可见。
        ``published_end`` 为排他上界。
        """
        cfg = get_config()
        window_days = resolve_news_window_days(
            news_max_age_days=getattr(cfg, "news_max_age_days", 3),
            news_strategy_profile=getattr(cfg, "news_strategy_profile", "short"),
        )
        anchor_date = created_at.date()
        fetched_start = created_at - timedelta(hours=6)
        fetched_end = created_at + timedelta(hours=6)
        published_start = datetime.combine(
            anchor_date - timedelta(days=max(0, window_days - 1)), time.min
        )
        published_end = datetime.combine(anchor_date + timedelta(days=2), time.min)
        return fetched_start, fetched_end, published_start, published_end

    def _matches_adopted_version(
        self,
        item: Any,
        adopted_fingerprints: set[str],
        adopted_version_keys: set[tuple[str, str, str, str]],
    ) -> bool:
        """supplement 排除：指纹优先；旧投影（无指纹）回退前缀键。

        指纹的 URL 段经 ``public_news_url`` 公开规范化（无链接合成键与空
        公开 URL 同一公开身份），时间精度由指纹规范化承载。
        """
        fingerprint = news_content_fingerprint(
            url=item.url,
            title=item.title,
            snippet=item.snippet or "",
            source=item.source,
            published_date=item.published_date,
        )
        if fingerprint and fingerprint in adopted_fingerprints:
            return True
        snippet = (item.snippet or "").strip()
        legacy_key = (
            public_news_url(item.url),
            (item.title or "").strip(),
            snippet[:200],
            (item.source or "").strip(),
        )
        return legacy_key in adopted_version_keys

    def resolve_and_get_diagnostics(self, record_id: str) -> Optional[Dict[str, Any]]:
        """
        Resolve record_id and return a user-facing run diagnostic summary.

        Legacy records without diagnostic snapshots return an ``unknown``
        summary instead of failing. Storage and JSON parsing errors are
        propagated so callers can surface backend failures accurately.
        """
        record = self._resolve_record(record_id)
        if not record:
            return None

        return build_run_diagnostic_summary(
            context_snapshot=self._parse_diagnostic_json_field(
                getattr(record, "context_snapshot", None),
                "context_snapshot",
            ),
            raw_result=self._parse_diagnostic_json_field(
                getattr(record, "raw_result", None),
                "raw_result",
            ),
            run_metadata=parse_report_run_metadata(
                getattr(record, "run_metadata", None)
            ),
            report_saved=True,
            query_id=getattr(record, "query_id", None),
            stock_code=getattr(record, "code", None),
        )

    def resolve_and_get_run_flow(
        self,
        record_id: str,
        *,
        code: Optional[str] = None,
        report_type: Optional[str] = None,
    ):
        """
        Resolve record_id and return a sanitized run-flow snapshot.

        Uses the same strict JSON parsing behavior as diagnostics so malformed
        persisted payloads surface as backend errors instead of partial graphs.
        """
        record = self._resolve_record(record_id, code=code, report_type=report_type)
        if not record:
            return None

        from src.services.run_flow import build_history_run_flow_snapshot

        return build_history_run_flow_snapshot(
            record,
            context_snapshot=self._parse_diagnostic_json_field(
                getattr(record, "context_snapshot", None),
                "context_snapshot",
            ),
            raw_result=self._parse_diagnostic_json_field(
                getattr(record, "raw_result", None),
                "raw_result",
            ),
        )

    @staticmethod
    def _parse_diagnostic_json_field(value: Any, field_name: str) -> Any:
        """Strict JSON parser for persisted diagnostic inputs."""
        if value is None:
            return None
        if isinstance(value, str):
            if not value.strip():
                return None
            try:
                return json.loads(value)
            except (json.JSONDecodeError, TypeError, ValueError) as exc:
                raise ValueError(f"invalid {field_name} JSON") from exc
        return value

    def get_history_detail_by_id(self, record_id: int) -> Optional[Dict[str, Any]]:
        """
        Get history report detail.

        Uses database primary key for precise query, avoiding returning incorrect records
        due to duplicate query_id in batch analysis.

        Args:
            record_id: Analysis history record primary key ID

        Returns:
            Complete analysis report dictionary, or None if not exists
        """
        try:
            record = self.db.get_analysis_history_by_id(record_id)
            if not record:
                return None
            return self._record_to_detail_dict(record)
        except Exception as e:
            logger.error(f"根据 ID 查询历史详情失败: {e}", exc_info=True)
            return None

    @staticmethod
    def _normalize_display_sniper_value(value: Any) -> Optional[str]:
        """Normalize sniper point values for history display."""
        if value is None:
            return None
        text = str(value).strip()
        if not text or text in {"-", "—", "N/A"}:
            return None
        return text

    def _get_display_sniper_points(
        self, record, raw_result: Any
    ) -> Dict[str, Optional[str]]:
        """Prefer raw dashboard sniper strings for history display, then fall back to numeric DB columns."""
        raw_points: Dict[str, Any] = {}
        if isinstance(raw_result, dict):
            for candidate in (raw_result.get("dashboard"), raw_result):
                if not isinstance(candidate, dict):
                    continue
                raw_points = (
                    cast(Dict[str, Any], find_sniper_points(candidate)) or raw_points
                )
                if any(
                    raw_points.get(k) is not None
                    for k in ("ideal_buy", "secondary_buy", "stop_loss", "take_profit")
                ):
                    break

        display_points: Dict[str, Optional[str]] = {}
        for field in ("ideal_buy", "secondary_buy", "stop_loss", "take_profit"):
            raw_value = self._normalize_display_sniper_value(raw_points.get(field))
            if raw_value is not None:
                display_points[field] = raw_value
                continue
            db_value = getattr(record, field, None)
            display_points[field] = str(db_value) if db_value is not None else None
        return display_points

    @staticmethod
    def _extract_market_review_content(record, raw_result: Any) -> Optional[str]:
        """Return persisted market review content from raw_result or news_content."""
        if isinstance(raw_result, dict):
            for field in ("raw_response", "market_review_report"):
                content = raw_result.get(field)
                if isinstance(content, str) and content.strip():
                    return content

        news_content = getattr(record, "news_content", None)
        if isinstance(news_content, str) and news_content.strip():
            return news_content
        return None

    def _record_to_detail_dict(self, record) -> Dict[str, Any]:
        """
        Convert an AnalysisHistory ORM record to a detail response dict.
        """
        raw_result = parse_json_field(record.raw_result)
        projected_score = self._project_guarded_raw_result(raw_result)

        model_used = (
            (raw_result or {}).get("model_used")
            if isinstance(raw_result, dict)
            else None
        )
        model_used = normalize_model_used(model_used)
        sniper_points = self._get_display_sniper_points(record, raw_result)

        context_snapshot = None
        if record.context_snapshot:
            try:
                context_snapshot = json.loads(record.context_snapshot)
            except json.JSONDecodeError:
                context_snapshot = record.context_snapshot

        # issue #173：按次运行/每只证券的最小输入状态；旧记录与坏载荷为 None。
        run_metadata = parse_report_run_metadata(
            getattr(record, "run_metadata", None)
        )

        market_review_content = None
        if getattr(record, "report_type", None) == "market_review":
            market_review_content = self._extract_market_review_content(
                record, raw_result
            )

        research_framework = None
        if getattr(record, "research_framework", None):
            try:
                research_framework = json.loads(record.research_framework)
            except json.JSONDecodeError:
                research_framework = record.research_framework

        bayesian_framework = None
        if getattr(record, "bayesian_framework", None):
            try:
                bayesian_framework = json.loads(record.bayesian_framework)
            except json.JSONDecodeError:
                bayesian_framework = record.bayesian_framework

        supply_chain = project_supply_chain_readback(
            self.db, record.code, parse_json_field(getattr(record, "supply_chain", None)), raw_result,
        )

        value_scenarios = None
        if getattr(record, "value_scenarios", None):
            try:
                value_scenarios = json.loads(record.value_scenarios)
            except json.JSONDecodeError:
                value_scenarios = record.value_scenarios

        investment_conclusion = None
        if getattr(record, "investment_conclusion", None):
            try:
                investment_conclusion = json.loads(record.investment_conclusion)
            except json.JSONDecodeError:
                investment_conclusion = record.investment_conclusion
        # PR #189: 存档老行投资结论 rationale 里的分析摘要摘录按再锚定审计
        # 投影（精确摘录相等才替换）；仅内存投影，raw_result/存档行不动。
        investment_conclusion = project_investment_conclusion_readback(
            investment_conclusion, raw_result
        )

        action_fields = self._decision_action_fields_for_record(record, raw_result)
        return {
            "id": record.id,
            "query_id": record.query_id,
            "stock_code": record.code,
            "stock_name": record.name,
            "report_type": record.report_type,
            "created_at": record.created_at.isoformat() if record.created_at else None,
            "model_used": model_used,
            "analysis_summary": (
                market_review_content
                # PR #189: 大盘复盘内容原样保留；个股摘要做再锚定一致性投影。
                or project_reanchored_summary(
                    record.analysis_summary,
                    reanchor_log_from_raw_result(raw_result),
                )
            ),
            "operation_advice": record.operation_advice,
            "action": action_fields["action"],
            "action_label": action_fields["action_label"],
            "trend_prediction": record.trend_prediction,
            "sentiment_score": (
                projected_score
                if projected_score is not None
                else record.sentiment_score
            ),
            "sentiment_label": self._get_sentiment_label(
                projected_score
                if projected_score is not None
                else (
                    record.sentiment_score
                    if record.sentiment_score is not None
                    else 50
                )
            ),
            "ideal_buy": sniper_points.get("ideal_buy"),
            "secondary_buy": sniper_points.get("secondary_buy"),
            "stop_loss": sniper_points.get("stop_loss"),
            "take_profit": sniper_points.get("take_profit"),
            "news_content": market_review_content or record.news_content,
            "raw_result": raw_result,
            "context_snapshot": context_snapshot,
            "run_metadata": run_metadata,
            "research_framework": research_framework,
            "bayesian_framework": bayesian_framework,
            "supply_chain": supply_chain,
            "value_scenarios": value_scenarios,
            "investment_conclusion": investment_conclusion,
        }

    def _decision_action_fields_for_record(
        self, record, raw_result: Any
    ) -> Dict[str, Any]:
        raw = raw_result if isinstance(raw_result, dict) else {}
        return cast(
            Dict[str, Any],
            build_action_fields(
                operation_advice=raw.get("operation_advice")
                or getattr(record, "operation_advice", None),
                explicit_action=raw.get("action"),
                report_type=getattr(record, "report_type", None),
                report_language=normalize_report_language(raw.get("report_language")),
            ),
        )

    def delete_history_records(self, record_ids: List[int]) -> int:
        """
        Delete specified analysis history records.

        Args:
            record_ids: List of history record primary key IDs

        Returns:
            Number of records actually deleted

        Raises:
            Exception: Re-raises any storage-layer exception so the API caller
                       receives a proper 500 error instead of a silent success.
        """
        return self.db.delete_analysis_history_records(record_ids)

    def get_news_intel(
        self,
        query_id: str,
        limit: int = 20,
        code: Optional[str] = None,
        record: Any = None,
    ) -> List[Dict[str, str]]:
        """
        Get news intelligence associated with a specified query_id.

        Args:
            query_id: Unique analysis identifier
            limit: Result limit
            code: Optional stock code scope (issue #175). Records sharing a
                batch query_id across securities never leak across stocks:
                only rows saved for this exact code are returned (filtered
                inside the query before limit).
            record: Optional already-resolved AnalysisHistory record. When
                given, the empty-result fallback anchors to this record's
                own stock/time window instead of reselecting the latest
                report under a shared query_id (issue #175).

        Returns:
            List of news intelligence (containing title, snippet, and url)

        Raises:
            Exception: storage failures propagate so callers can surface
                backend errors instead of a silent empty list.
        """
        # 最终复审 3：发布窗口边界绑进 SQL 直查（limit 之前），过期行不挤占
        # 限额；legacy 直读语义保留未知日期（IS NULL OR in bounds）。
        published_start: Optional[datetime] = None
        published_end: Optional[datetime] = None
        if record is not None and getattr(record, "created_at", None):
            _, _, published_start, published_end = self._report_news_window_bounds(
                record.created_at
            )
        records = self.db.get_news_intel_by_query_id(
            query_id=query_id,
            limit=limit,
            code=code,
            published_start=published_start,
            published_end=published_end,
        )

        if not records:
            if record is not None:
                records = self._fallback_news_by_analysis_context(
                    query_id=query_id,
                    limit=limit,
                    code=record.code,
                    created_at=record.created_at,
                )
            else:
                records = self._fallback_news_by_analysis_context(
                    query_id=query_id, limit=limit
                )

        items: List[Dict[str, str]] = []
        for news_row in records:
            snippet = (news_row.snippet or "").strip()
            if len(snippet) > 200:
                snippet = f"{snippet[:197]}..."
            items.append(
                {
                    "title": news_row.title,
                    "snippet": snippet,
                    "url": public_news_url(news_row.url),
                    "evidence_class": NEWS_EVIDENCE_CLASS_UNKNOWN,
                }
            )

        return items

    def _fallback_news_by_analysis_context(
        self,
        query_id: str,
        limit: int,
        *,
        code: Optional[str] = None,
        created_at: Optional[datetime] = None,
    ) -> List[Any]:
        """
        Fallback by analysis context when direct query_id lookup returns no news.

        Typical scenarios:
        - URL-level dedup keeps one canonical news row across repeated analyses.
        - Legacy records may have different historical query_id strategies.

        When ``code``/``created_at`` come from an already-resolved record
        (issue #175), the fallback anchors to that record instead of
        reselecting "the latest report under a shared query_id" — which
        could belong to a different security in the same batch.
        """
        if code is None or created_at is None:
            records = self.db.get_analysis_history(query_id=query_id, limit=1)
            if not records:
                return []

            analysis = records[0]
            code = analysis.code
            created_at = analysis.created_at
        if not code or not created_at:
            return []

        # 窗口条件在 SQL 选择前生效（issue #175 复审）：抓取窗口与发布日期
        # 窗口都以报告为锚，不按 now 截断；窗外行不得挤占 limit。
        fetched_start, fetched_end, published_start, published_end = (
            self._report_news_window_bounds(created_at)
        )
        candidates = self.db.get_news_intel_in_window(
            code,
            fetched_start=fetched_start,
            fetched_end=fetched_end,
            published_start=published_start,
            published_end=published_end,
            limit=max(limit * 5, 50),
        )
        return candidates[:limit]

    def _get_sentiment_label(self, score: int) -> str:
        """
        Get sentiment label based on score.

        Args:
            score: Sentiment score (0-100)

        Returns:
            Sentiment label
        """
        if score >= 80:
            return "极度乐观"
        elif score >= 60:
            return "乐观"
        elif score >= 40:
            return "中性"
        elif score >= 20:
            return "悲观"
        else:
            return "极度悲观"

    def get_markdown_report(self, record_id: str) -> Optional[str]:
        """
        Generate a Markdown report for a single analysis history record.

        This method reconstructs an AnalysisResult from the stored raw_result
        and generates a detailed Markdown report similar to the push notifications.

        Args:
            record_id: integer PK (as string) or query_id string

        Returns:
            Markdown formatted report string, or None if record not found

        Raises:
            MarkdownReportGenerationError: If report generation fails due to internal errors
        """
        record = self._resolve_record(record_id)
        if not record:
            logger.warning(f"get_markdown_report: record not found for {record_id}")
            return None

        # Rebuild AnalysisResult from raw_result
        raw_result = parse_json_field(record.raw_result)
        if not raw_result:
            logger.error(f"get_markdown_report: raw_result is empty for {record_id}")
            raise MarkdownReportGenerationError(
                f"raw_result is empty or invalid for record {record_id}",
                record_id=record_id,
            )

        if getattr(record, "report_type", None) == "market_review":
            markdown_report = self._extract_market_review_content(record, raw_result)
            if markdown_report:
                return markdown_report
            logger.error(
                f"get_markdown_report: market review report is empty for {record_id}"
            )
            raise MarkdownReportGenerationError(
                f"market review report is empty for record {record_id}",
                record_id=record_id,
            )

        try:
            result = self._rebuild_analysis_result(raw_result, record)
        except Exception as e:
            logger.error(
                f"get_markdown_report: failed to rebuild AnalysisResult for {record_id}: {e}",
                exc_info=True,
            )
            raise MarkdownReportGenerationError(
                f"Failed to rebuild AnalysisResult: {str(e)}", record_id=record_id
            ) from e

        if not result:
            logger.error(
                f"get_markdown_report: _rebuild_analysis_result returned None for {record_id}"
            )
            raise MarkdownReportGenerationError(
                "Failed to rebuild AnalysisResult from raw_result", record_id=record_id
            )

        # issue #173 复审：进程重启后的历史/独立 Markdown 重建与通知渲染
        # 消费同一份持久化元数据（统一 typed 读契约），新闻状态行真实。
        result.report_run_metadata = parse_report_run_metadata(
            getattr(record, "run_metadata", None)
        )

        # Generate Markdown report
        try:
            daily_provenance = self._extract_daily_provenance(record)
            return self._generate_single_stock_markdown(result, record, daily_provenance)
        except Exception as e:
            logger.error(
                f"get_markdown_report: failed to generate markdown for {record_id}: {e}",
                exc_info=True,
            )
            raise MarkdownReportGenerationError(
                f"Failed to generate markdown report: {str(e)}", record_id=record_id
            ) from e

    def _extract_daily_provenance(self, record) -> Dict[str, Optional[str]]:
        """从已保存 context_snapshot 读日线三字段（issue #86），不补查不推断。"""
        snapshot = parse_json_field(getattr(record, "context_snapshot", None))
        enhanced = snapshot.get("enhanced_context") if isinstance(snapshot, dict) else None
        if not isinstance(enhanced, dict):
            return {}
        provenance: Dict[str, Optional[str]] = {}
        for key in ("daily_history_source", "daily_price_mode", "daily_history_as_of"):
            value = enhanced.get(key)
            if isinstance(value, str) and value.strip():
                provenance[key] = value.strip()
        return provenance

    def _rebuild_analysis_result(
        self, raw_result: Dict[str, Any], record
    ) -> Optional[AnalysisResult]:
        """
        Rebuild an AnalysisResult object from stored raw_result dict.

        Args:
            raw_result: The parsed raw_result JSON dict
            record: The AnalysisHistory ORM record

        Returns:
            AnalysisResult object or None
        """
        try:
            from src.analyzer import AnalysisResult

            # Issue #172: legacy guarded rows read back the canonical score.
            project_guardrail_readback(raw_result)

            # Extract dashboard data if available
            dashboard = raw_result.get("dashboard", {})

            # Build AnalysisResult with available data
            return AnalysisResult(
                code=raw_result.get("code", record.code),
                name=raw_result.get("name", record.name),
                sentiment_score=raw_result.get(
                    "sentiment_score",
                    record.sentiment_score if record.sentiment_score is not None else 50,
                ),
                trend_prediction=raw_result.get(
                    "trend_prediction", record.trend_prediction or ""
                ),
                operation_advice=raw_result.get(
                    "operation_advice", record.operation_advice or ""
                ),
                decision_type=raw_result.get("decision_type", "hold"),
                confidence_level=raw_result.get("confidence_level", "中"),
                report_language=normalize_report_language(
                    raw_result.get("report_language")
                ),
                action=raw_result.get("action"),
                action_label=raw_result.get("action_label"),
                dashboard=dashboard,
                trend_analysis=raw_result.get("trend_analysis", ""),
                short_term_outlook=raw_result.get("short_term_outlook", ""),
                medium_term_outlook=raw_result.get("medium_term_outlook", ""),
                technical_analysis=raw_result.get("technical_analysis", ""),
                ma_analysis=raw_result.get("ma_analysis", ""),
                volume_analysis=raw_result.get("volume_analysis", ""),
                pattern_analysis=raw_result.get("pattern_analysis", ""),
                fundamental_analysis=raw_result.get("fundamental_analysis", ""),
                sector_position=raw_result.get("sector_position", ""),
                company_highlights=raw_result.get("company_highlights", ""),
                news_summary=raw_result.get("news_summary", record.news_content or ""),
                market_sentiment=raw_result.get("market_sentiment", ""),
                hot_topics=raw_result.get("hot_topics", ""),
                analysis_summary=project_reanchored_summary(
                    raw_result.get(
                        "analysis_summary", record.analysis_summary or ""
                    ),
                    reanchor_log_from_raw_result(raw_result),
                ),
                key_points=raw_result.get("key_points", ""),
                risk_warning=raw_result.get("risk_warning", ""),
                buy_reason=raw_result.get("buy_reason", ""),
                market_snapshot=raw_result.get("market_snapshot"),
                search_performed=raw_result.get("search_performed", False),
                data_sources=raw_result.get("data_sources", ""),
                success=raw_result.get("success", True),
                error_message=raw_result.get("error_message"),
                current_price=raw_result.get("current_price"),
                change_pct=raw_result.get("change_pct"),
                model_used=raw_result.get("model_used"),
            )
        except Exception as e:
            logger.error(f"Failed to rebuild AnalysisResult: {e}", exc_info=True)
            return None

    def _generate_single_stock_markdown(
        self, result: AnalysisResult, record, daily_provenance: Optional[Dict[str, Optional[str]]] = None
    ) -> str:
        """
        Generate a Markdown report for a single stock analysis.

        This follows the same format as NotificationService.generate_dashboard_report()
        using dashboard structured data for detailed report.

        Args:
            result: The AnalysisResult object
            record: The AnalysisHistory ORM record
            daily_provenance: 已保存快照中的日线溯源三字段；缺省/为空保持旧内容

        Returns:
            Markdown formatted report string
        """
        report_date = (
            record.created_at.strftime("%Y-%m-%d")
            if record.created_at
            else datetime.now().strftime("%Y-%m-%d")
        )
        report_time = (
            record.created_at.strftime("%H:%M:%S")
            if record.created_at
            else datetime.now().strftime("%H:%M:%S")
        )
        report_language = normalize_report_language(
            getattr(result, "report_language", "zh")
        )
        labels = get_report_labels(report_language)
        analysis_date_label = "Analysis Date" if report_language == "en" else "分析日期"
        report_time_label = "Report Time" if report_language == "en" else "报告生成时间"
        reason_label = "Rationale" if report_language == "en" else "操作理由"
        risk_warning_label = "Risk Warning" if report_language == "en" else "风险提示"
        technical_heading = "Technicals" if report_language == "en" else "技术面"
        ma_label = "Moving Averages" if report_language == "en" else "均线"
        volume_analysis_label = "Volume" if report_language == "en" else "量能"
        news_heading = "News Flow" if report_language == "en" else "消息面"

        # Escape markdown special characters in stock name
        name_escaped = (
            self._escape_md(
                get_localized_stock_name(result.name, result.code, report_language)
            )
            or result.code
        )

        # Get signal level
        signal_text, signal_emoji, signal_tag = self._get_signal_level(result)
        dashboard = (
            result.dashboard
            if hasattr(result, "dashboard") and result.dashboard
            else {}
        )

        report_lines = [
            f"# 📊 {name_escaped} ({result.code}) {labels['report_title']}",
            "",
            f"> {analysis_date_label}: **{report_date}** | {report_time_label}: {report_time}",
            "",
        ]

        # issue #86：已保存快照里的实际日线溯源（来源/口径/日线实际截止）。
        # 只呈现已存字段：原源兜底无口径字段即不发明；旧记录无元数据保持旧内容。
        source = (daily_provenance or {}).get("daily_history_source")
        if source:
            parts = [f"{labels['daily_source_label']} **{source}**"]
            mode = (daily_provenance or {}).get("daily_price_mode")
            if mode:
                parts.append(f"{labels['daily_mode_label']} {mode}")
            as_of = (daily_provenance or {}).get("daily_history_as_of")
            if as_of:
                parts.append(f"{labels['daily_cutoff_label']} {as_of}")
            report_lines.extend(
                [
                    f"> {labels['daily_history_heading']}: {'｜'.join(parts)}",
                    "",
                ]
            )
        # issue #173 二次复审：已采纳行情字段的实际来源与观测时间紧凑披露
        # （含整源接管、未知时间；被拒字段不声称），与通知/详情同一元数据。
        adopted_quote_line = render_adopted_quote_provenance_text(
            (getattr(result, "report_run_metadata", None) or {}).get(
                "adopted_quote_fields"
            ),
            report_language=report_language,
        )
        if adopted_quote_line:
            report_lines.extend(
                [
                    f"> {labels['quote_provenance_label']}: {adopted_quote_line}",
                    "",
                ]
            )
        report_lines.extend(["---", ""])

        # ========== 舆情与基本面概览（放在最前面）==========
        intel = dashboard.get("intelligence", {}) if dashboard else {}
        # issue #173 复审：新闻检索状态行与通知渲染同一份元数据；
        # intel 为空时状态行独立成立（检索失败通常无舆情内容）。
        news_status_line = news_status_line_for_result(result, report_language)
        if intel or news_status_line:
            report_lines.extend(
                [
                    f"### 📰 {labels['info_heading']}",
                    "",
                ]
            )
            if news_status_line:
                report_lines.extend([f"**⚠️ {news_status_line}**", ""])
            # 舆情情绪总结
            if intel.get("sentiment_summary"):
                report_lines.append(
                    f"**💭 {labels['sentiment_summary_label']}**: {intel['sentiment_summary']}"
                )
            # 业绩预期
            if intel.get("earnings_outlook"):
                report_lines.append(
                    f"**📊 {labels['earnings_outlook_label']}**: {intel['earnings_outlook']}"
                )
            # 风险警报（醒目显示）
            risk_alerts = intel.get("risk_alerts", [])
            if risk_alerts:
                report_lines.append("")
                report_lines.append(f"**🚨 {labels['risk_alerts_label']}**:")
                for alert in risk_alerts:
                    report_lines.append(f"- {alert}")
            # 利好催化
            catalysts = intel.get("positive_catalysts", [])
            if catalysts:
                report_lines.append("")
                report_lines.append(f"**✨ {labels['positive_catalysts_label']}**:")
                for cat in catalysts:
                    report_lines.append(f"- {cat}")
            # 最新消息
            if intel.get("latest_news"):
                report_lines.append("")
                report_lines.append(
                    f"**📢 {labels['latest_news_label']}**: {intel['latest_news']}"
                )
            report_lines.append("")

        # ========== 核心结论 ==========
        core = dashboard.get("core_conclusion", {}) if dashboard else {}
        one_sentence = core.get("one_sentence", result.analysis_summary)
        time_sense = core.get("time_sensitivity", labels["default_time_sensitivity"])
        pos_advice = core.get("position_advice", {})

        report_lines.extend(
            [
                f"### 📌 {labels['core_conclusion_heading']}",
                "",
                f"**{signal_emoji} {signal_text}** | {localize_trend_prediction(result.trend_prediction, report_language)}",
                "",
                f"> **{labels['one_sentence_label']}**: {one_sentence}",
                "",
                f"⏰ **{labels['time_sensitivity_label']}**: {time_sense}",
                "",
            ]
        )
        # 持仓分类建议
        if pos_advice:
            report_lines.extend(
                [
                    f"| {labels['position_status_label']} | {labels['action_advice_label']} |",
                    "|---------|---------|",
                    f"| 🆕 **{labels['no_position_label']}** | {pos_advice.get('no_position', localize_operation_advice(result.operation_advice, report_language))} |",
                    f"| 💼 **{labels['has_position_label']}** | {pos_advice.get('has_position', labels['continue_holding'])} |",
                    "",
                ]
            )

        # ========== 行情快照 ==========
        self._append_market_snapshot_to_report(report_lines, result, labels)

        # ========== 数据透视 ==========
        data_persp = dashboard.get("data_perspective", {}) if dashboard else {}
        if data_persp:
            trend_data = data_persp.get("trend_status", {})
            price_data = data_persp.get("price_position", {})
            vol_data = data_persp.get("volume_analysis", {})
            chip_data = data_persp.get("chip_structure", {})

            report_lines.extend(
                [
                    f"### 📊 {labels['data_perspective_heading']}",
                    "",
                ]
            )
            # 趋势状态
            if trend_data:
                is_bullish = (
                    f"✅ {labels['yes_label']}"
                    if trend_data.get("is_bullish", False)
                    else f"❌ {labels['no_label']}"
                )
                report_lines.extend(
                    [
                        f"**{labels['ma_alignment_label']}**: {trend_data.get('ma_alignment', 'N/A')} | "
                        f"{labels['bullish_alignment_label']}: {is_bullish} | "
                        f"{labels['trend_strength_label']}: {trend_data.get('trend_score', 'N/A')}/100",
                        "",
                    ]
                )
            # 价格位置
            if price_data:
                raw_bias_status = price_data.get("bias_status", "N/A")
                bias_status = localize_bias_status(raw_bias_status, report_language)
                bias_emoji = get_bias_status_emoji(raw_bias_status)
                report_lines.extend(
                    [
                        f"| {labels['price_metrics_label']} | {labels['current_price_label']} |",
                        "|---------|------|",
                        f"| {labels['current_price_label']} | {price_data.get('current_price', 'N/A')} |",
                        f"| {labels['ma5_label']} | {price_data.get('ma5', 'N/A')} |",
                        f"| {labels['ma10_label']} | {price_data.get('ma10', 'N/A')} |",
                        f"| {labels['ma20_label']} | {price_data.get('ma20', 'N/A')} |",
                        f"| {labels['bias_ma5_label']} | {price_data.get('bias_ma5', 'N/A')}% {bias_emoji}{bias_status} |",
                        f"| {labels['support_level_label']} | {price_data.get('support_level', 'N/A')} |",
                        f"| {labels['resistance_level_label']} | {price_data.get('resistance_level', 'N/A')} |",
                        "",
                    ]
                )
            # 量能分析
            if vol_data:
                report_lines.extend(
                    [
                        f"**{labels['volume_label']}**: {labels['volume_ratio_label']} {vol_data.get('volume_ratio', 'N/A')} "
                        f"({vol_data.get('volume_status', '')}) | {labels['turnover_rate_label']} {vol_data.get('turnover_rate', 'N/A')}%",
                        f"💡 *{vol_data.get('volume_meaning', '')}*",
                        "",
                    ]
                )
            # 筹码结构
            if chip_data:
                if is_chip_structure_unavailable(chip_data):
                    report_lines.extend(
                        [
                            f"**{labels['chip_label']}**: {get_chip_unavailable_reason(chip_data, report_language)}",
                            "",
                        ]
                    )
                else:
                    raw_chip_health = chip_data.get("chip_health", "N/A")
                    chip_health = localize_chip_health(raw_chip_health, report_language)
                    normalized_chip_health = str(raw_chip_health or "").strip().lower()
                    if normalized_chip_health in {"健康", "healthy"}:
                        chip_emoji = "✅"
                    elif normalized_chip_health in {"一般", "average"}:
                        chip_emoji = "⚠️"
                    else:
                        chip_emoji = "🚨"
                    report_lines.extend(
                        [
                            f"**{labels['chip_label']}**: {chip_data.get('profit_ratio', 'N/A')} | {chip_data.get('avg_cost', 'N/A')} | "
                            f"{chip_data.get('concentration', 'N/A')} {chip_emoji}{chip_health}",
                            "",
                        ]
                    )

        # ========== 作战计划 ==========
        battle = dashboard.get("battle_plan", {}) if dashboard else {}
        if battle:
            report_lines.extend(
                [
                    f"### 🎯 {labels['battle_plan_heading']}",
                    "",
                ]
            )
            # 狙击点位
            sniper = battle.get("sniper_points", {})
            if sniper:
                report_lines.extend(
                    [
                        f"**📍 {labels['action_points_heading']}**",
                        "",
                        f"| {labels['action_points_heading']} | {labels['current_price_label']} |",
                        "|---------|------|",
                        f"| 🎯 {labels['ideal_buy_label']} | {self._clean_sniper_value(sniper.get('ideal_buy', 'N/A'))} |",
                        f"| 🔵 {labels['secondary_buy_label']} | {self._clean_sniper_value(sniper.get('secondary_buy', 'N/A'))} |",
                        f"| 🛑 {labels['stop_loss_label']} | {self._clean_sniper_value(sniper.get('stop_loss', 'N/A'))} |",
                        f"| 🎊 {labels['take_profit_label']} | {self._clean_sniper_value(sniper.get('take_profit', 'N/A'))} |",
                        "",
                    ]
                )
            # 仓位策略
            position = battle.get("position_strategy", {})
            if position:
                report_lines.extend(
                    [
                        f"**💰 {labels['suggested_position_label']}**: {position.get('suggested_position', 'N/A')}",
                        f"- {labels['entry_plan_label']}: {position.get('entry_plan', 'N/A')}",
                        f"- {labels['risk_control_label']}: {position.get('risk_control', 'N/A')}",
                        "",
                    ]
                )
            # 检查清单
            checklist = battle.get("action_checklist", []) if battle else []
            if checklist:
                report_lines.extend(
                    [
                        f"**✅ {labels['checklist_heading']}**",
                        "",
                    ]
                )
                for item in checklist:
                    report_lines.append(f"- {item}")
                report_lines.append("")

        # ========== 如果没有 dashboard，显示传统格式 ==========
        if not dashboard:
            # 操作理由
            if result.buy_reason:
                report_lines.extend(
                    [
                        f"**💡 {reason_label}**: {result.buy_reason}",
                        "",
                    ]
                )
            # 风险提示
            if result.risk_warning:
                report_lines.extend(
                    [
                        f"**⚠️ {risk_warning_label}**: {result.risk_warning}",
                        "",
                    ]
                )
            # 技术面分析
            if result.ma_analysis or result.volume_analysis:
                report_lines.extend(
                    [
                        f"### 📊 {technical_heading}",
                        "",
                    ]
                )
                if result.ma_analysis:
                    report_lines.append(f"**{ma_label}**: {result.ma_analysis}")
                if result.volume_analysis:
                    report_lines.append(
                        f"**{volume_analysis_label}**: {result.volume_analysis}"
                    )
                report_lines.append("")
            # 消息面（issue #173 复审：重建 Markdown 与通知消费同一份
            # 持久化元数据，新闻检索状态行真实一致）
            news_status_line = news_status_line_for_result(result, report_language)
            if news_status_line:
                report_lines.extend(
                    [
                        f"### 📰 {news_heading}",
                        f"⚠️ {news_status_line}",
                        "",
                    ]
                )
            if result.news_summary:
                if not news_status_line:
                    report_lines.extend([f"### 📰 {news_heading}"])
                report_lines.extend(
                    [
                        f"{result.news_summary}",
                        "",
                    ]
                )

        # ========== 底部 ==========
        report_lines.extend(
            [
                "---",
                "",
                f"*{labels['generated_at_label']}: {report_time}*",
            ]
        )

        return "\n".join(report_lines)

    @staticmethod
    def _escape_md(text: Optional[str]) -> str:
        """Escape markdown special characters."""
        if not text:
            return ""
        return text.replace("*", r"\*")

    @staticmethod
    def _clean_sniper_value(value: Any) -> str:
        """Clean sniper point value for display."""
        if value is None:
            return "N/A"
        text = str(value).strip()
        if not text or text in ("-", "—", "N/A", "None"):
            return "N/A"
        return text

    def _get_signal_level(self, result: AnalysisResult) -> Tuple[str, str, str]:
        """Get signal level based on sentiment score and decision type."""
        return get_signal_level(
            result.operation_advice,
            result.sentiment_score,
            getattr(result, "report_language", "zh"),
            action=getattr(result, "action", None),
        )

    @staticmethod
    def _safe_format_number(value: Any, fmt: str = ".2f") -> str:
        """
        Safely format a numeric value that may be a string.

        Args:
            value: The value to format (may be int, float, or string like "12.34" or "N/A")
            fmt: Format string (default: ".2f")

        Returns:
            Formatted string or original string if not a valid number
        """
        if value is None:
            return "N/A"
        if isinstance(value, (int, float)):
            return f"{value:{fmt}}"
        if isinstance(value, str):
            value = value.strip()
            if not value or value in ("N/A", "-", "—", "None"):
                return "N/A"
            try:
                return f"{float(value):{fmt}}"
            except (ValueError, TypeError):
                return cast(str, value)
        return str(value)

    @staticmethod
    def _append_market_snapshot_to_report(
        lines: List[str],
        result: AnalysisResult,
        labels: Dict[str, str],
    ) -> None:
        """Append market snapshot data to report lines."""
        snapshot = getattr(result, "market_snapshot", None)
        if not snapshot:
            return

        lines.extend(
            [
                f"### 📈 {labels['market_snapshot_heading']}",
                "",
                f"| {labels['price_metrics_label']} | {labels['current_price_label']} |",
                "|------|------|",
            ]
        )

        # Price info
        current_price = (
            snapshot.get("price")
            or snapshot.get("current_price")
            or result.current_price
        )
        change_pct = (
            snapshot.get("change_pct") or snapshot.get("pct_chg") or result.change_pct
        )
        if current_price is not None:
            current_str = HistoryService._safe_format_number(current_price, ".2f")
            if change_pct is not None:
                if isinstance(change_pct, str) and change_pct.strip().endswith("%"):
                    change_str = change_pct.strip()
                else:
                    change_str = (
                        f"{HistoryService._safe_format_number(change_pct, '+.2f')}%"
                    )
            else:
                change_str = "--"
            lines.append(
                f"| {labels['current_price_label']} | **{current_str}** ({change_str}) |"
            )

        # Other metrics
        metrics = [
            (labels["open_label"], "open", ".2f"),
            (labels["high_label"], "high", ".2f"),
            (labels["low_label"], "low", ".2f"),
            (labels["volume_label"], "volume", ",.0f"),
            (labels["amount_label"], "amount", ",.0f"),
        ]
        for label, key, fmt in metrics:
            value = snapshot.get(key)
            if value is not None:
                formatted = HistoryService._safe_format_number(value, fmt)
                lines.append(f"| {label} | {formatted} |")

        lines.extend(["", "---", ""])
