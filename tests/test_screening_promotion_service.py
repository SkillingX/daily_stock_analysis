# -*- coding: utf-8 -*-
"""候选晋升服务测试：run 资格/过期、canonical 匹配、逐码稳定结果与操作级幂等。

幂等语义（pinned）：
- 同一晋升操作（同 run + action + 规范码）最多产出一份报告；任务完成
  或服务重启后重试同一操作返回 already_promoted，不创建新任务。
- 队列中的任务（含其他入口提交的 in-flight 任务）表现为 duplicate。
- 已记录任务失败/取消且无历史报告时，同一操作可重放提交并更新账本。
- 不同 run 或其他显式操作不受账本约束，按既有准入语义正常提交。
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

from src.config import Config
from src.core.config_manager import ConfigManager
from src.storage import DatabaseManager
from src.services.system_config_service import SystemConfigService
from src.services.screening.promotion import (
    CandidatePromotionService,
    ScreeningRunExpiredError,
    ScreeningRunNotFoundError,
)
from src.services.task_queue import DuplicateTaskError, TaskInfo, TaskStatus

# 2026-12-18 是周五：当日盘中时钟与 2026-12-19（周六）时钟的有效会话日
# 均为 2026-12-18；2026-12-17 的运行相对周五时钟已过期。
_NOW_INTRADAY = __import__("datetime").datetime(
    2026, 12, 18, 10, 31, 0, tzinfo=ZoneInfo("Asia/Shanghai")
)
_NOW_NEXT_SESSION = __import__("datetime").datetime(
    2026, 12, 21, 10, 0, 0, tzinfo=ZoneInfo("Asia/Shanghai")
)

_RUN_ID = "abc123def456"


def _stored_run(session_date: str = "2026-12-18") -> Dict[str, Any]:
    result = {
        "persisted": True,
        "session_date": session_date,
        "candidates": [
            {"rank": 1, "code": "600000", "name": "样本股份"},
            {"rank": 2, "code": "000001", "name": "平安银行"},
        ],
    }
    return {
        "run_id": _RUN_ID,
        "engine": "builtin",
        "strategy": "dual_low",
        "status": "completed",
        "session_date": session_date,
        "result": result,
    }


class _RecordingTaskQueue:
    """提交面替身：记录 submit_tasks_batch 调用，支持可控 in-flight 状态。

    形状与 AnalysisTaskQueue 一致（返回真实 TaskInfo/DuplicateTaskError），
    只是不真的执行分析——执行层由 API 集成回归覆盖。
    """

    def __init__(self, *, auto_complete: bool = False) -> None:
        self.submitted: List[List[str]] = []
        self.tasks: Dict[str, TaskInfo] = {}
        self.in_flight: Dict[str, str] = {}  # dedupe key -> task_id
        self._counter = 0
        self.auto_complete = auto_complete

    def submit_tasks_batch(
        self, stock_codes: List[str], **kwargs: Any
    ) -> Tuple[List[TaskInfo], List[DuplicateTaskError]]:
        admission_callback = kwargs.get("admission_callback")
        self.submitted.append(list(stock_codes))
        accepted: List[TaskInfo] = []
        duplicates: List[DuplicateTaskError] = []
        created: List[TaskInfo] = []
        for code in stock_codes:
            if code in self.in_flight:
                existing = self.in_flight[code]
                duplicates.append(DuplicateTaskError(code, existing))
                continue
            self._counter += 1
            task = TaskInfo(task_id=f"task-{self._counter:03d}", stock_code=code)
            self.tasks[task.task_id] = task
            self.in_flight[code] = task.task_id
            accepted.append(task)
            created.append(task)
        # 与真实队列同形：准入回调接收 accepted+duplicates（含仅重复批
        # 次），在作业开始前执行，失败则整批回滚（不执行任何作业）。
        if admission_callback is not None:
            try:
                admission_callback(accepted, duplicates)
            except Exception:
                for task in created:
                    del self.tasks[task.task_id]
                    if self.in_flight.get(task.stock_code) == task.task_id:
                        del self.in_flight[task.stock_code]
                raise
        for task in accepted:
            if self.auto_complete:
                self.finish(task.task_id)
        return accepted, duplicates

    def get_task(self, task_id: str) -> Optional[TaskInfo]:
        return self.tasks.get(task_id)

    def finish(self, task_id: str, *, result: Optional[Dict[str, Any]] = None) -> None:
        task = self.tasks[task_id]
        task.status = TaskStatus.COMPLETED
        task.result = result if result is not None else {"report": {}}
        self._release_in_flight(task.stock_code, task_id)

    def fail(self, task_id: str) -> None:
        task = self.tasks[task_id]
        task.status = TaskStatus.FAILED
        task.error = "分析失败"
        self._release_in_flight(task.stock_code, task_id)

    def _release_in_flight(self, stock_code: str, task_id: str) -> None:
        # 对齐真实队列语义：任务进入终态时移除 in-flight 去重键。
        if self.in_flight.get(stock_code) == task_id:
            del self.in_flight[stock_code]


class PromotionServiceTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        DatabaseManager.reset_instance()
        self.db = DatabaseManager(db_url=f"sqlite:///{Path(self._tmp.name) / 'promo.db'}")
        self.env_path = Path(self._tmp.name) / ".env"
        self.env_path.write_text("STOCK_LIST=600519\n", encoding="utf-8")
        self.system_config = SystemConfigService(
            manager=ConfigManager(env_path=self.env_path)
        )
        self.queue = _RecordingTaskQueue()
        from src.repositories.screening_repo import ScreeningRunRepository

        self.repo = ScreeningRunRepository(db_manager=self.db)
        self._seed_run(_stored_run())
        self.service = CandidatePromotionService(
            config=Config(screening_builtin_enabled=True),
            db_manager=self.db,
            system_config_service=self.system_config,
            task_queue=self.queue,
        )

    def tearDown(self) -> None:
        DatabaseManager.reset_instance()
        self._tmp.cleanup()

    def _seed_run(self, run: Dict[str, Any]) -> None:
        import json

        from src.storage import ScreeningRun

        self.repo.save(
            ScreeningRun(
                run_id=run["run_id"],
                engine=run["engine"],
                market="cn",
                strategy=run["strategy"],
                strategy_version="1.2",
                status="completed",
                snapshot_source="eastmoney_clist",
                snapshot_as_of="2026-12-18T10:31:00+08:00",
                snapshot_observed_at="2026-12-18T10:30:00+08:00",
                snapshot_phase="intraday",
                session_date=run["session_date"],
                snapshot_count=100,
                eligible_count=90,
                after_filter_count=2,
                candidate_count=2,
                params_json="{}",
                result_json=json.dumps(run["result"], ensure_ascii=False),
            )
        )

    def _by_code(self, outcome: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
        return {item["code"]: item for item in outcome["items"]}

    # --- run 资格 ---

    def test_unknown_run_raises_not_found(self) -> None:
        with self.assertRaises(ScreeningRunNotFoundError):
            self.service.promote(now=_NOW_INTRADAY, run_id="missing", action="watchlist", codes=["600000"])

    def test_expired_run_raises(self) -> None:
        """会话滚动后（下一交易日）旧 run 不可晋升。"""
        with self.assertRaises(ScreeningRunExpiredError):
            self.service.promote(
                run_id=_RUN_ID,
                action="watchlist",
                codes=["600000"],
                now=_NOW_NEXT_SESSION,
            )

    def test_disabled_builtin_rejected_before_any_lookup(self) -> None:
        service = CandidatePromotionService(
            config=Config(screening_builtin_enabled=False),
            db_manager=self.db,
            system_config_service=self.system_config,
            task_queue=self.queue,
        )
        with self.assertRaises(Exception) as ctx:
            service.promote(run_id=_RUN_ID, action="watchlist", codes=["600000"])
        self.assertIn("未启用", str(ctx.exception))

    def test_weekend_still_within_session_window(self) -> None:
        """周六时钟的当前有效会话日仍是周五——周五 run 未过期。"""
        now_saturday = __import__("datetime").datetime(
            2026, 12, 19, 11, 0, 0, tzinfo=ZoneInfo("Asia/Shanghai")
        )
        outcome = self.service.promote(
            run_id=_RUN_ID, action="watchlist", codes=["600000"], now=now_saturday
        )
        self.assertEqual("added", self._by_code(outcome)["600000"]["status"])

    # --- canonical 匹配与逐码结果 ---

    def test_alias_forms_match_same_candidate_and_dedupe(self) -> None:
        outcome = self.service.promote(
            now=_NOW_INTRADAY,
            run_id=_RUN_ID,
            action="watchlist",
            codes=["600000", "SH600000", "600000.SH"],
        )
        # 三个等价变体收敛为同一条 per-code 结果，不重复写自选。
        self.assertEqual(1, len(outcome["items"]))
        item = self._by_code(outcome)["600000"]
        self.assertEqual("added", item["status"])
        self.assertEqual("600000", item["requested_code"])
        self.assertEqual(["600519", "600000"], self._watchlist())

    def test_unlisted_and_invalid_codes_rejected_per_code(self) -> None:
        outcome = self.service.promote(
            now=_NOW_INTRADAY,
            run_id=_RUN_ID,
            action="watchlist",
            codes=["600000", "999999", "not-a-code", "000001"],
        )
        by_code = self._by_code(outcome)
        self.assertEqual("added", by_code["600000"]["status"])
        # 6 位数字但不在该 run 候选：not_in_run；非候选形（无法归一为
        # 6 位数字）：invalid_code，canonical 为空且保留原始输入。
        self.assertEqual("rejected", by_code["999999"]["status"])
        self.assertEqual("not_in_run", by_code["999999"]["reason"])
        non_candidate = [i for i in outcome["items"] if i["requested_code"] == "not-a-code"]
        self.assertEqual(1, len(non_candidate))
        self.assertEqual("rejected", non_candidate[0]["status"])
        self.assertEqual("invalid_code", non_candidate[0]["reason"])
        self.assertEqual("", non_candidate[0]["code"])
        self.assertEqual("added", by_code["000001"]["status"])
        self.assertEqual(["600519", "600000", "000001"], self._watchlist())

    def test_watchlist_already_present_reports_duplicate(self) -> None:
        self.service.promote(now=_NOW_INTRADAY, run_id=_RUN_ID, action="watchlist", codes=["600000"])
        outcome = self.service.promote(
            now=_NOW_INTRADAY,
            run_id=_RUN_ID, action="watchlist", codes=["SH600000"]
        )
        item = self._by_code(outcome)["600000"]
        self.assertEqual("duplicate", item["status"])
        self.assertEqual(["600519", "600000"], self._watchlist())

    # --- analysis 幂等 ---

    def test_analysis_submits_and_records_promotion(self) -> None:
        outcome = self.service.promote(
            now=_NOW_INTRADAY,
            run_id=_RUN_ID, action="analysis", codes=["600000", "000001"]
        )
        by_code = self._by_code(outcome)
        self.assertEqual("submitted", by_code["600000"]["status"])
        self.assertEqual("submitted", by_code["000001"]["status"])
        self.assertEqual([["600000", "000001"]], self.queue.submitted)
        row = self._ledger("600000")
        self.assertEqual(by_code["600000"]["task_id"], row["task_id"])

    def test_analysis_exact_repeat_while_in_flight_is_duplicate(self) -> None:
        first = self.service.promote(now=_NOW_INTRADAY, run_id=_RUN_ID, action="analysis", codes=["600000"])
        task_id = first["items"][0]["task_id"]
        repeat = self.service.promote(
            now=_NOW_INTRADAY,
            run_id=_RUN_ID, action="analysis", codes=["600000"]
        )
        item = self._by_code(repeat)["600000"]
        self.assertEqual("duplicate", item["status"])
        self.assertEqual(task_id, item["existing_task_id"])
        self.assertEqual(1, len(self.queue.submitted))  # 不重复提交

    def test_analysis_alias_repeat_while_in_flight_is_duplicate(self) -> None:
        self.service.promote(now=_NOW_INTRADAY, run_id=_RUN_ID, action="analysis", codes=["600000"])
        repeat = self.service.promote(
            now=_NOW_INTRADAY,
            run_id=_RUN_ID, action="analysis", codes=["600000.SH"]
        )
        self.assertEqual("duplicate", self._by_code(repeat)["600000"]["status"])

    def test_analysis_repeat_after_completion_does_not_create_another_task(self) -> None:
        first = self.service.promote(now=_NOW_INTRADAY, run_id=_RUN_ID, action="analysis", codes=["600000"])
        task_id = first["items"][0]["task_id"]
        self.queue.finish(task_id)
        repeat = self.service.promote(
            now=_NOW_INTRADAY,
            run_id=_RUN_ID, action="analysis", codes=["600000"]
        )
        item = self._by_code(repeat)["600000"]
        self.assertEqual("already_promoted", item["status"])
        self.assertEqual(task_id, item["existing_task_id"])
        self.assertEqual(1, len(self.queue.submitted))

    def test_analysis_repeat_after_restart_uses_history_not_memory(self) -> None:
        """重启语义：队列内存清空，账本 + 分析历史仍判 already_promoted。"""
        first = self.service.promote(now=_NOW_INTRADAY, run_id=_RUN_ID, action="analysis", codes=["600000"])
        task_id = first["items"][0]["task_id"]
        self.queue.tasks.clear()
        self.queue.in_flight.clear()
        with self.db.session_scope() as session:
            from src.storage import AnalysisHistory

            session.add(
                AnalysisHistory(
                    query_id=task_id,
                    code="600000",
                    name="样本股份",
                    report_type="detailed",
                    sentiment_score=70.0,
                )
            )
        repeat = self.service.promote(
            now=_NOW_INTRADAY,
            run_id=_RUN_ID, action="analysis", codes=["600000"]
        )
        item = self._by_code(repeat)["600000"]
        self.assertEqual("already_promoted", item["status"])
        self.assertEqual(task_id, item["existing_task_id"])
        self.assertEqual(1, len(self.queue.submitted))

    def test_analysis_retry_after_failed_task_without_report_replays(self) -> None:
        """已记录任务失败且无历史报告：同一操作重放提交并更新账本。"""
        first = self.service.promote(now=_NOW_INTRADAY, run_id=_RUN_ID, action="analysis", codes=["600000"])
        task_id = first["items"][0]["task_id"]
        self.queue.fail(task_id)
        retry = self.service.promote(
            now=_NOW_INTRADAY,
            run_id=_RUN_ID, action="analysis", codes=["600000"]
        )
        item = self._by_code(retry)["600000"]
        self.assertEqual("submitted", item["status"])
        self.assertNotEqual(task_id, item["task_id"])
        self.assertEqual(2, len(self.queue.submitted))
        self.assertEqual(item["task_id"], self._ledger("600000")["task_id"])

    def test_failed_task_with_saved_report_is_already_promoted(self) -> None:
        """终态失败但历史已落库：复用已保存报告 task_id，零队列重提交。

        真实管线在 _build_analysis_response 之前已 save_analysis_history
        （src/core/pipeline.py）——最终响应组装失败让队列任务显示 FAILED，
        但报告已生成；重开会对已付费报告再次提交。修复前内存 FAILED 立即
        reopen，正是协调者 Uvicorn 故障复现中模型调用从 1 涨到 2 的路径。
        """
        first = self.service.promote(now=_NOW_INTRADAY, run_id=_RUN_ID, action="analysis", codes=["600000"])
        task_id = first["items"][0]["task_id"]
        self.queue.fail(task_id)
        with self.db.session_scope() as session:
            from src.storage import AnalysisHistory

            session.add(
                AnalysisHistory(
                    query_id=task_id,
                    code="600000",
                    name="样本股份",
                    report_type="detailed",
                    sentiment_score=70.0,
                )
            )
        retry = self.service.promote(
            now=_NOW_INTRADAY,
            run_id=_RUN_ID, action="analysis", codes=["600000"]
        )
        item = self._by_code(retry)["600000"]
        self.assertEqual("already_promoted", item["status"])
        self.assertEqual(task_id, item["existing_task_id"])
        self.assertEqual(1, len(self.queue.submitted))  # 零队列重提交

    def test_failed_task_history_unavailable_rejects_without_submit(self) -> None:
        """终态失败与重启后走同一历史判定：历史读失败按 fail-closed 拒绝。"""
        from src.services.screening.promotion import PromotionLedgerUnavailableError

        first = self.service.promote(now=_NOW_INTRADAY, run_id=_RUN_ID, action="analysis", codes=["600000"])
        task_id = first["items"][0]["task_id"]
        self.queue.fail(task_id)
        original = self.db.get_analysis_history

        def broken_history(*args: Any, **kwargs: Any) -> List[Any]:
            raise RuntimeError("history unavailable")

        self.db.get_analysis_history = broken_history  # type: ignore[method-assign]
        try:
            with self.assertRaises(PromotionLedgerUnavailableError):
                self.service.promote(
                    now=_NOW_INTRADAY,
                    run_id=_RUN_ID, action="analysis", codes=["600000"]
                )
        finally:
            self.db.get_analysis_history = original  # type: ignore[method-assign]
        self.assertEqual(1, len(self.queue.submitted))

    def test_ledger_read_failure_rejects_without_any_dispatch(self) -> None:
        """账本初始读取失败：与凭据写入同契约（503），零队列请求。"""
        from unittest.mock import patch

        from src.repositories.screening_repo import ScreeningPromotionRepository
        from src.services.screening.promotion import PromotionLedgerUnavailableError

        with patch.object(
            ScreeningPromotionRepository,
            "list_for_run",
            side_effect=RuntimeError("db down"),
        ):
            with self.assertRaises(PromotionLedgerUnavailableError):
                self.service.promote(
                    now=_NOW_INTRADAY,
                    run_id=_RUN_ID, action="analysis", codes=["600000"]
                )
        self.assertEqual(0, len(self.queue.submitted))
        self.assertEqual({}, self.queue.tasks)
        self.assertEqual({}, self.queue.in_flight)

    def test_in_flight_task_from_other_entry_is_duplicate_and_recorded(self) -> None:
        """其他入口（普通分析）已提交的同码任务：晋升判 duplicate 并记账，
        该任务完成后同操作重试不得创建第二份报告。"""
        self.queue.in_flight["600000"] = "task-ordinary"
        self.queue.tasks["task-ordinary"] = TaskInfo(
            task_id="task-ordinary", stock_code="600000"
        )
        promote = self.service.promote(
            now=_NOW_INTRADAY,
            run_id=_RUN_ID, action="analysis", codes=["600000"]
        )
        item = self._by_code(promote)["600000"]
        self.assertEqual("duplicate", item["status"])
        self.assertEqual("task-ordinary", item["existing_task_id"])
        self.assertEqual("task-ordinary", self._ledger("600000")["task_id"])

        self.queue.finish("task-ordinary")
        repeat = self.service.promote(
            now=_NOW_INTRADAY,
            run_id=_RUN_ID, action="analysis", codes=["600000"]
        )
        self.assertEqual(
            "already_promoted", self._by_code(repeat)["600000"]["status"]
        )
        # 仅第一次尝试调用过队列提交（返回 duplicate）；重试不再提交。
        self.assertEqual(1, len(self.queue.submitted))

    def test_new_run_is_a_new_operation(self) -> None:
        """新 run 是新的显式操作：已完成晋升的码可正常再次提交。"""
        first = self.service.promote(now=_NOW_INTRADAY, run_id=_RUN_ID, action="analysis", codes=["600000"])
        self.queue.finish(first["items"][0]["task_id"])
        self._seed_run(
            {**_stored_run(), "run_id": "newrun000001", "result": _stored_run()["result"]}
        )
        outcome = self.service.promote(
            now=_NOW_INTRADAY,
            run_id="newrun000001", action="analysis", codes=["600000"]
        )
        self.assertEqual("submitted", self._by_code(outcome)["600000"]["status"])
        self.assertEqual(2, len(self.queue.submitted))

    def test_concurrent_same_operation_submits_once(self) -> None:
        """并发同操作：临界区串行化下快速完成的任务也不会被二次提交。"""
        import threading

        queue = _RecordingTaskQueue(auto_complete=True)
        self.service = CandidatePromotionService(
            config=Config(screening_builtin_enabled=True),
            db_manager=self.db,
            system_config_service=self.system_config,
            task_queue=queue,
        )
        barrier = threading.Barrier(2)
        outcomes: List[Dict[str, Any]] = []

        def worker() -> None:
            barrier.wait()
            outcomes.append(
                self.service.promote(
                    now=_NOW_INTRADAY,
                    run_id=_RUN_ID, action="analysis", codes=["600000"]
                )
            )

        threads = [threading.Thread(target=worker) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=15)
        statuses = sorted(
            item["status"] for outcome in outcomes for item in outcome["items"]
        )
        self.assertEqual(["already_promoted", "submitted"], statuses)
        self.assertEqual(1, len(queue.submitted))

    def test_whitespace_and_oversize_codes_rejected_without_blocking_valid(self) -> None:
        """混合畸形+合法输入：畸形逐码拒绝且响应契约成立，合法码照常生效。"""
        from src.services.screening.contract import CandidatePromotionResponse

        malformed = ["   ", "x" * 32, "\ufb03" * 32]
        outcome = self.service.promote(
            now=_NOW_INTRADAY,
            run_id=_RUN_ID,
            action="watchlist",
            codes=[*malformed, "600000"],
        )
        by_code = self._by_code(outcome)
        self.assertEqual("added", by_code["600000"]["status"])
        # 非 A 股候选形（含 Unicode 连字大写膨胀）以空 canonical + invalid_code
        # 逐码拒绝，保留原始输入，不产生超界响应形态。
        malformed_items = [item for item in outcome["items"] if item["code"] == ""]
        self.assertEqual(3, len(malformed_items))
        self.assertEqual(
            {item["requested_code"] for item in malformed_items}, set(malformed)
        )
        for item in malformed_items:
            self.assertEqual("rejected", item["status"])
            self.assertEqual("invalid_code", item["reason"])
        # 响应经严格契约模型验证不 500，且副作用仅来自合法码。
        payload = CandidatePromotionResponse(**outcome)
        self.assertEqual(1, payload.added_count)
        self.assertEqual(3, payload.rejected_count)
        self.assertEqual(["600519", "600000"], self._watchlist())

    def test_history_unavailable_rejects_without_submit(self) -> None:
        """账本判定所需历史不可用：明确拒绝，不做新的队列请求。"""
        from src.services.screening.promotion import PromotionLedgerUnavailableError

        first = self.service.promote(now=_NOW_INTRADAY, run_id=_RUN_ID, action="analysis", codes=["600000"])
        self.assertEqual("submitted", first["items"][0]["status"])
        self.queue.tasks.clear()
        self.queue.in_flight.clear()

        original = self.db.get_analysis_history

        def broken_history(*args: Any, **kwargs: Any) -> List[Any]:
            raise RuntimeError("history unavailable")

        self.db.get_analysis_history = broken_history  # type: ignore[method-assign]
        try:
            with self.assertRaises(PromotionLedgerUnavailableError):
                self.service.promote(
                    now=_NOW_INTRADAY,
                    run_id=_RUN_ID, action="analysis", codes=["600000"]
                )
        finally:
            self.db.get_analysis_history = original  # type: ignore[method-assign]
        self.assertEqual(1, len(self.queue.submitted))  # 重试未产生新提交

    def test_receipt_write_failure_runs_no_job_and_retry_is_safe(self) -> None:
        """凭据写入失败：整批零作业运行；重试干净提交并记账。"""
        from unittest.mock import patch

        from src.repositories.screening_repo import ScreeningPromotionRepository

        with patch.object(
            ScreeningPromotionRepository,
            "record_many",
            side_effect=RuntimeError("db down"),
        ):
            with self.assertRaises(RuntimeError):
                self.service.promote(
                    now=_NOW_INTRADAY,
                    run_id=_RUN_ID, action="analysis", codes=["600000", "000001"]
                )
        self.assertEqual(1, len(self.queue.submitted))  # 尝试过一次提交
        self.assertEqual({}, self.queue.tasks)  # 但零作业运行
        self.assertEqual({}, self.queue.in_flight)

        retry = self.service.promote(
            now=_NOW_INTRADAY,
            run_id=_RUN_ID, action="analysis", codes=["600000", "000001"]
        )
        by_code = self._by_code(retry)
        self.assertEqual("submitted", by_code["600000"]["status"])
        self.assertEqual("submitted", by_code["000001"]["status"])
        self.assertEqual(2, len(self.queue.submitted))
        self.assertEqual(2, len(self.queue.tasks))
        self.assertEqual(
            by_code["600000"]["task_id"], self._ledger("600000")["task_id"]
        )

    def test_mixed_batch_storage_failure_runs_no_new_job(self) -> None:
        """混合批次（新码+外部 in-flight 码）凭据写失败：无新作业、503 语义、重试收敛。"""
        from unittest.mock import patch

        from src.repositories.screening_repo import ScreeningPromotionRepository
        from src.services.screening.promotion import PromotionLedgerUnavailableError

        # 外部入口已提交 000001（in-flight）；fresh 只有 600000。
        self.queue.in_flight["000001"] = "task-ordinary"
        self.queue.tasks["task-ordinary"] = TaskInfo(
            task_id="task-ordinary", stock_code="000001"
        )
        with patch.object(
            ScreeningPromotionRepository, "record_many", side_effect=RuntimeError("db")
        ):
            with self.assertRaises(PromotionLedgerUnavailableError):
                self.service.promote(
                    now=_NOW_INTRADAY,
                    run_id=_RUN_ID, action="analysis", codes=["600000", "000001"]
                )
        self.assertEqual(1, len(self.queue.submitted))
        self.assertNotIn("600000", self.queue.in_flight)  # 新码零作业运行

        retry = self.service.promote(
            now=_NOW_INTRADAY,
            run_id=_RUN_ID, action="analysis", codes=["600000", "000001"]
        )
        by_code = self._by_code(retry)
        self.assertEqual("submitted", by_code["600000"]["status"])
        self.assertEqual("duplicate", by_code["000001"]["status"])
        self.assertEqual("task-ordinary", self._ledger("000001")["task_id"])

    def test_mixed_batch_reports_stable_per_code_outcomes(self) -> None:
        """部分已晋升的批次：新码提交、旧码 already、坏码 rejected。"""
        first = self.service.promote(now=_NOW_INTRADAY, run_id=_RUN_ID, action="analysis", codes=["600000"])
        self.queue.finish(first["items"][0]["task_id"])
        mixed = self.service.promote(
            now=_NOW_INTRADAY,
            run_id=_RUN_ID,
            action="analysis",
            codes=["600000", "000001", "999999"],
        )
        by_code = self._by_code(mixed)
        self.assertEqual("already_promoted", by_code["600000"]["status"])
        self.assertEqual("submitted", by_code["000001"]["status"])
        self.assertEqual("rejected", by_code["999999"]["status"])
        self.assertEqual([["600000"], ["000001"]], self.queue.submitted)

    # --- 辅助 ---

    def _watchlist(self) -> List[str]:
        value = self.env_path.read_text(encoding="utf-8")
        for line in value.splitlines():
            if line.startswith("STOCK_LIST="):
                return [c for c in line.split("=", 1)[1].split(",") if c]
        return []

    def _ledger(self, code: str) -> Dict[str, Any]:
        from src.repositories.screening_repo import ScreeningPromotionRepository

        repo = ScreeningPromotionRepository(db_manager=self.db)
        row = repo.get(run_id=_RUN_ID, action="analysis", code=code)
        assert row is not None, "账本行应存在"
        return row


if __name__ == "__main__":
    unittest.main()
