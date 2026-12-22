# -*- coding: utf-8 -*-
"""候选晋升服务：把已持久化内置选股 run 的合格候选显式加入自选或提交分析。

服务端权威校验（页面提供的行情、风险标记或元数据一律不作依据）：
- run 必须存在、engine=builtin、已启用内置选股；
- run 的 session_date 必须等于当前有效会话日（``builtin_engine
  .effective_session_date``），会话滚动即过期——快照不再代表当前会话；
- 请求码经 canonical 归一后必须命中该 run 存储结果中的候选；
- 逐码稳定结果：listed/alias/duplicate 输入各自得到确定结局。

analysis 动作复用现有任务队列准入（in-flight 去重、批量回滚）并写
晋升账本（screening_promotions）：同一晋升操作（run+action+规范码）
最多产出一份报告——任务完成或服务重启后重试返回 already_promoted，
任务失败/取消且无历史报告时同操作重放。watchlist 动作复用
``SystemConfigService.mutate_stock_list`` 的幂等合并写契约。筛选与
重排路径不经过本服务，不产生任何写入。
"""

from __future__ import annotations

import logging
import re
import threading
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

from src.config import Config
from src.core.market_policy import MarketDisabledError, require_stock_market
from src.repositories.screening_repo import ScreeningPromotionRepository
from src.services.screening import builtin_engine
from src.services.screening.service import (
    BuiltinScreeningService,
    ScreeningDisabledError,
)
from src.services.system_config_service import SystemConfigService
from src.services.task_queue import (
    TaskStatus as QueueTaskStatus,
    get_task_queue,
)

logger = logging.getLogger(__name__)

PROMOTION_ACTIONS: Tuple[str, ...] = ("watchlist", "analysis")

_IN_FLIGHT_STATUSES = frozenset(
    {
        QueueTaskStatus.PENDING,
        QueueTaskStatus.PROCESSING,
        QueueTaskStatus.CANCEL_REQUESTED,
    }
)

# 同一晋升操作（账本读 → 队列提交 → 记账）在应用进程内的串行化：
# 只靠队列 in-flight 去重存在窗口——首个任务快速完成并移除去重键后，
# 并发的第二请求会在读到账本行之前重复提交，产出第二份付费报告。
# 晋升是低频显式操作，进程级单锁足够（多实例部署本就有文档限制）。
_PROMOTION_HANDOFF_LOCK = threading.Lock()


class PromotionLedgerUnavailableError(RuntimeError):
    """晋升判定所需的分析历史不可用：拒绝请求，不做另一次队列/模型请求。"""


def canonical_candidate_code(code: str) -> str:
    """晋升与候选匹配的规范码形态：去交易所前后缀，统一大写。"""
    from data_provider.base import canonical_stock_code, normalize_stock_code

    return canonical_stock_code(normalize_stock_code((code or "").strip()))


class ScreeningRunNotFoundError(LookupError):
    """晋升目标 run 不存在或不是内置引擎运行。"""


class ScreeningRunExpiredError(RuntimeError):
    """晋升目标 run 的会话已滚动，快照不再代表当前有效会话。"""


@dataclass(frozen=True)
class _ResolvedCode:
    """一次晋升请求内单个输入的解析结果（canonical 收敛后逐码稳定）。"""

    requested_code: str
    canonical: str
    reason: Optional[str] = None  # None=合格；否则 rejected 原因

    @property
    def ok(self) -> bool:
        return self.reason is None


def _item(
    resolved: _ResolvedCode,
    *,
    status: str,
    task_id: Optional[str] = None,
    existing_task_id: Optional[str] = None,
) -> Dict[str, Any]:
    return {
        "code": resolved.canonical,
        "requested_code": resolved.requested_code,
        "status": status,
        "task_id": task_id,
        "existing_task_id": existing_task_id,
        "reason": resolved.reason,
    }


class CandidatePromotionService:
    def __init__(
        self,
        config: Config,
        db_manager: Optional[Any] = None,
        system_config_service: Optional[SystemConfigService] = None,
        task_queue: Optional[Any] = None,
    ):
        self.config = config
        self._db_manager = db_manager
        self._system_config = system_config_service or SystemConfigService()
        self._task_queue = task_queue
        self._screening = BuiltinScreeningService(config, db_manager=db_manager)
        self._promotions = (
            ScreeningPromotionRepository(db_manager=db_manager)
            if db_manager is not None
            else ScreeningPromotionRepository()
        )

    @property
    def task_queue(self) -> Any:
        return self._task_queue if self._task_queue is not None else get_task_queue()

    def promote(
        self,
        *,
        run_id: str,
        action: str,
        codes: Sequence[str],
        now: Optional[Any] = None,
    ) -> Dict[str, Any]:
        """执行一次显式晋升，返回逐码稳定结果与计数。"""
        if action not in PROMOTION_ACTIONS:
            raise ValueError(f"不支持的晋升动作: {action}")
        if not bool(getattr(self.config, "screening_builtin_enabled", False)):
            raise ScreeningDisabledError(
                "内置选股未启用：设置 SCREENING_BUILTIN_ENABLED=true 后可用"
            )

        run = self._screening.get_run(run_id)
        if run is None:
            raise ScreeningRunNotFoundError(f"选股运行 {run_id} 不存在")

        current_session = builtin_engine.effective_session_date(now)
        if str(run.get("session_date") or "") != current_session:
            raise ScreeningRunExpiredError(
                f"选股运行 {run_id} 的会话（{run.get('session_date')}）已结束，"
                f"当前有效会话为 {current_session}，不可晋升"
            )

        candidates = {
            canonical_candidate_code(c.get("code"))
            for c in (run.get("result") or {}).get("candidates", [])
            if c.get("code")
        }
        resolved = self._resolve_codes(codes, candidates)

        if action == "watchlist":
            items = self._promote_watchlist(resolved)
        else:
            items = self._promote_analysis(run_id, resolved)

        counts: Dict[str, int] = {}
        for item in items:
            counts[item["status"]] = counts.get(item["status"], 0) + 1
        return {
            "run_id": run_id,
            "action": action,
            "session_date": run.get("session_date"),
            "items": items,
            "submitted_count": counts.get("submitted", 0),
            "added_count": counts.get("added", 0),
            "duplicate_count": counts.get("duplicate", 0),
            "already_promoted_count": counts.get("already_promoted", 0),
            "rejected_count": counts.get("rejected", 0),
        }

    # --- 解析 ---

    def _resolve_codes(
        self, codes: Sequence[str], candidates: set[str]
    ) -> List[_ResolvedCode]:
        """canonical 收敛去重；等价变体共享同一条结果。

        canonical 形态强制为 A 股候选形（归一化后整体 6 位 ASCII 数字，
        与内置引擎候选一致）：不满足的畸形输入（任意 Unicode/超长码）以
        空 canonical + invalid_code 逐码拒绝，保留原始输入——保证响应
        契约有界，畸形码不会让其他合法码产生副作用后在响应验证阶段失败。
        """
        resolved: List[_ResolvedCode] = []
        seen: set[str] = set()
        for raw in codes:
            text = (raw or "").strip()
            if not text:
                resolved.append(_ResolvedCode(raw or "", "", reason="invalid_code"))
                continue
            canonical = canonical_candidate_code(text)
            if not re.fullmatch(r"[0-9]{6}", canonical):
                resolved.append(_ResolvedCode(text, "", reason="invalid_code"))
                continue
            if canonical in seen:
                continue  # 等价变体：首现形态已有结果
            seen.add(canonical)
            try:
                require_stock_market(text, self.config.enabled_markets)
                reason: Optional[str] = (
                    None if canonical in candidates else "not_in_run"
                )
            except MarketDisabledError:
                reason = "market_disabled"
            resolved.append(_ResolvedCode(text, canonical, reason=reason))
        return resolved

    # --- watchlist ---

    def _promote_watchlist(
        self, resolved: List[_ResolvedCode]
    ) -> List[Dict[str, Any]]:
        """经 mutate_stock_list 幂等合并写；已在自选 = duplicate。"""
        addable = [r.canonical for r in resolved if r.ok]
        items = [_item(r, status="rejected") for r in resolved if not r.ok]
        if not addable:
            return items
        mutation = self._system_config.mutate_stock_list(add=addable)
        added = set(mutation.added)
        for r in resolved:
            if not r.ok:
                continue
            status = "added" if r.canonical in added else "duplicate"
            items.append(_item(r, status=status))
        return items

    # --- analysis ---

    def _promote_analysis(
        self, run_id: str, resolved: List[_ResolvedCode]
    ) -> List[Dict[str, Any]]:
        """账本 + 队列准入联合判定；新码提交并记账，重放不建第二份报告。

        账本读 → 凭据写入 → 任务入队的整个 handoff 在同一进程级临界区内
        串行：凭据经队列准入回调在 ``_data_lock`` 内、任何作业开始执行
        之前落库——凭据写入失败时整批任务按既有回滚语义撤销、零作业运
        行，调用方可安全重试（重开只发生在确认任务/报告缺失时）。
        并发同操作因此不可能在账本行可见之前重复入队。
        """
        items = [_item(r, status="rejected") for r in resolved if not r.ok]
        eligible = [r for r in resolved if r.ok]
        if not eligible:
            return items

        with _PROMOTION_HANDOFF_LOCK:
            try:
                ledger_rows = self._promotions.list_for_run(
                    run_id=run_id, action="analysis"
                )
            except Exception as exc:
                # 与凭据写入同契约：账本判定不可用时明确拒绝（503），
                # 不做任何新的队列/模型请求。
                logger.error(
                    "晋升账本读取失败（run_id=%s）: %s（拒绝本次请求）", run_id, exc
                )
                raise PromotionLedgerUnavailableError(
                    "晋升账本暂不可用，未提交任何请求"
                ) from exc
            ledger = {row["code"]: row["task_id"] for row in ledger_rows}
            fresh: List[_ResolvedCode] = []
            for r in eligible:
                existing = ledger.get(r.canonical)
                if existing is None:
                    fresh.append(r)
                    continue
                verdict, task_id = self._resolve_recorded(existing)
                if verdict == "reopen":
                    fresh.append(r)
                else:
                    items.append(
                        _item(
                            r,
                            status=verdict,
                            existing_task_id=task_id,
                        )
                    )
            if not fresh:
                return items

            def _write_receipts(
                accepted_tasks: List[Any],
                queue_duplicates: List[Any],
            ) -> None:
                """队列准入回调：ID 与重复项确定后、作业开始前落账本。

                本批 accepted 与 duplicate（含其他入口提交的 in-flight 同
                码任务，完成后同操作重试不得创建第二份报告）的凭据在同一
                事务内持久化；写失败时新作业尚未运行，整批以失败结算。
                """
                rows: List[Dict[str, str]] = [
                    {
                        "run_id": run_id,
                        "action": "analysis",
                        "code": task.stock_code,
                        "task_id": task.task_id,
                    }
                    for task in accepted_tasks
                ]
                for dup in queue_duplicates:
                    rows.append(
                        {
                            "run_id": run_id,
                            "action": "analysis",
                            "code": canonical_candidate_code(dup.stock_code),
                            "task_id": dup.existing_task_id,
                        }
                    )
                try:
                    self._promotions.record_many(rows)
                except Exception as exc:
                    logger.error(
                        "晋升凭据写入失败：本批未运行任何作业（run_id=%s）", run_id
                    )
                    raise PromotionLedgerUnavailableError(
                        "晋升账本写入失败，本批任务未执行，请稍后重试"
                    ) from exc

            accepted, duplicates = self.task_queue.submit_tasks_batch(
                stock_codes=[r.canonical for r in fresh],
                report_type="detailed",
                admission_callback=_write_receipts,
            )
            # submit_tasks_batch 契约：fresh 中每个码恰好出现在 accepted
            # 或 duplicates 之一；直接按返回元组构建结果（契约破坏会以
            # KeyError 显式失败，不静默降级）。
            accepted_by_code = {
                canonical_candidate_code(task.stock_code): task.task_id
                for task in accepted
            }
            duplicate_by_code = {
                canonical_candidate_code(dup.stock_code): dup.existing_task_id
                for dup in duplicates
            }

        for r in fresh:
            task_id = accepted_by_code[r.canonical] if r.canonical in accepted_by_code else None
            if task_id is not None:
                items.append(_item(r, status="submitted", task_id=task_id))
                continue
            items.append(
                _item(r, status="duplicate", existing_task_id=duplicate_by_code[r.canonical])
            )
        return items

    def _resolve_recorded(self, task_id: str) -> Tuple[str, str]:
        """账本已记录任务的现状判定：duplicate / already_promoted / reopen。"""
        task = self.task_queue.get_task(task_id)
        if task is not None:
            status = (
                task.status
                if isinstance(task.status, QueueTaskStatus)
                else QueueTaskStatus(str(getattr(task, "value", task.status)))
            )
            if status in _IN_FLIGHT_STATUSES:
                return "duplicate", task_id
            if status == QueueTaskStatus.COMPLETED:
                return "already_promoted", task_id
            # 终态（FAILED/CANCELLED 等）不能凭内存状态断定未产出报告：
            # 真实管线在最终响应组装失败前已把分析历史落库，此时重开
            # 会对已生成的付费报告重复提交。与重启后一样走持久化历史
            # 判定（有历史 → already_promoted；确认无历史 → reopen）。
        # 服务重启后内存队列清空：以分析历史判定该任务是否产出了报告。
        # 历史不可用时不得重开——重开可能对已生成的付费报告重复提交；
        # 明确拒绝请求，不做任何新的队列/模型请求。
        try:
            records = self._analysis_history(query_id=task_id)
        except Exception as exc:
            logger.error(
                "晋升判定读分析历史失败 task_id=%s: %s（拒绝本次请求）", task_id, exc
            )
            raise PromotionLedgerUnavailableError(
                f"晋升账本所需的分析历史暂不可用，未提交任何请求（task_id={task_id}）"
            ) from exc
        if records:
            return "already_promoted", task_id
        return "reopen", task_id

    def _analysis_history(self, *, query_id: str) -> List[Any]:
        db = self._db_manager
        if db is None:
            from src.storage import DatabaseManager

            db = DatabaseManager.get_instance()
        return db.get_analysis_history(query_id=query_id, limit=1)
