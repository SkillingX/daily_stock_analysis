# -*- coding: utf-8 -*-
"""issue #159 单元：财务/板块专项共享的报告文件预占原语。

两入口委托 ``src.services.report_file_claim.claim_report_file``。ID 形状、
候选规则（含查库绑定）与耗尽日志由各服务持有；预占文件的占用/故障清理
语义由共享原语承载（见其 docstring），既有 #125 测试回归其委托正确性。
这里只补 #125 缺失的面：共享原语的文件冲突重试与重试耗尽（真实 tmp 文件
+ 真实 tmp SQLite），以及两服务真实 ``_claim_report_file`` 入口的文件冲突
分支与线程竞态。
"""
from __future__ import annotations

import importlib
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterator, List

import pytest

# 两服务 seam：(模块名, 产物目录名, 字面候选 base, 生产候选模板, 生产 ID 形状)
_SEAMS: List[Any] = [
    pytest.param("src.services.financial_analysis_service",
                 "financial_analysis", "fa_20261216090000",
                 "{base}_{n}", r"fa_\d{14}_\d+", id="financial"),
    pytest.param("src.services.sector_analysis_service",
                 "sector_analysis", "sa_202612160900",
                 "{base}{n}", r"sa_\d{12}\d+", id="sector"),
]


@pytest.fixture
def tmp_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    """真实 tmp SQLite：patch src.storage.get_db 指向独立库，结束恢复。"""
    from src.storage import DatabaseManager

    monkeypatch.setattr(DatabaseManager, "_instance", None)
    database = DatabaseManager(f"sqlite:///{tmp_path / 'claim.sqlite'}")
    monkeypatch.setattr("src.storage.get_db", lambda: database)
    yield database
    database._engine.dispose()


@pytest.fixture
def claim_dir(tmp_path: Path) -> Path:
    d = tmp_path / "claim_shared"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _claim(claim_dir: Path, candidates: List[str], db: Any) -> Any:
    """字面候选序列调用共享原语（occupied 经真实 tmp db 查询）。"""
    from src.services.report_file_claim import claim_report_file

    seq = iter(candidates)
    return claim_report_file(
        claim_dir,
        lambda: next(seq),
        lambda rid: db.get_financial_analysis_report(rid) is not None,
    )


class TestClaimSharedPrimitive:
    def test_file_collision_retries_and_keeps_foreign_file(
        self, claim_dir: Path, tmp_db: Any
    ) -> None:
        """候选文件已存在（无 DB 记录）→ 换下一候选；他人已有文件不动。"""
        foreign = claim_dir / "fx_20261216090000_1.md"
        foreign.write_text("已有文件", encoding="utf-8")  # 无 DB 记录的文件冲突
        claimed = _claim(claim_dir, ["fx_20261216090000_1", "fx_20261216090000_2"], tmp_db)
        assert claimed is not None
        rid, path = claimed
        assert rid == "fx_20261216090000_2"  # 首候选文件冲突被跳过
        assert path.read_text(encoding="utf-8") == ""
        assert foreign.read_text(encoding="utf-8") == "已有文件"  # 他人文件未被清掉

    def test_exhausted_retries_return_none_without_orphans(
        self, claim_dir: Path, tmp_db: Any
    ) -> None:
        """连续 100 个候选全部文件冲突 → 返回 None，不留预占文件。"""
        candidates = [f"fx_20261216090000_{n}" for n in range(100)]
        for rid in candidates:
            (claim_dir / f"{rid}.md").write_text("占用", encoding="utf-8")
        assert _claim(claim_dir, candidates, tmp_db) is None
        assert not (claim_dir / "fx_20261216090000_100.md").exists()


class TestServiceSeamClaim:
    """两服务真实 ``_claim_report_file`` 入口（#125 无的面）。"""

    @pytest.mark.parametrize("module_name,dir_name,base,candidate_fmt,id_pattern", _SEAMS)
    def test_file_collision_retries_with_service_id_shape(
        self, module_name: str, dir_name: str, base: str, candidate_fmt: str,
        id_pattern: str,
        tmp_path: Path, tmp_db: Any, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        svc = importlib.import_module(module_name)
        monkeypatch.setattr(svc, "_REPORT_DIR", tmp_path / dir_name)
        first = candidate_fmt.format(base=base, n=1)  # 生产分配器真实形态的首候选
        (svc.get_report_dir() / f"{first}.md").write_text("占用", encoding="utf-8")
        ints = iter([1, 2])
        monkeypatch.setattr(svc, "uuid4", lambda: SimpleNamespace(int=next(ints)))

        claimed = svc._claim_report_file(base)
        assert claimed is not None  # 首候选文件冲突 → 次候选分配
        rid, path = claimed
        assert rid == candidate_fmt.format(base=base, n=2)
        assert re.fullmatch(id_pattern, rid)  # ID 形状/白名单兼容不变
        assert path.exists()
        assert (svc.get_report_dir() / f"{first}.md").read_text(
            encoding="utf-8") == "占用"  # 他人文件未被清掉

    @pytest.mark.parametrize("module_name,dir_name,base,candidate_fmt,id_pattern", _SEAMS)
    def test_two_threads_colliding_on_service_claim(
        self, module_name: str, dir_name: str, base: str, candidate_fmt: str,
        id_pattern: str,
        tmp_path: Path, tmp_db: Any, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """并发抢同一候选（真实服务入口）：O_EXCL 仲裁恰一线程独占成功，
        另一线程换专属候选，两者各得独占文件，互不破坏。"""
        svc = importlib.import_module(module_name)
        monkeypatch.setattr(svc, "_REPORT_DIR", tmp_path / dir_name)
        ints = iter([1, 1, 2])  # 首轮两线程同候选（竞态），随后专属候选
        monkeypatch.setattr(svc, "uuid4", lambda: SimpleNamespace(int=next(ints)))
        threads_ready = threading.Barrier(2)

        def _race(tag: int) -> str:
            threads_ready.wait(timeout=8)
            claimed = svc._claim_report_file(base)
            assert claimed is not None
            return claimed[0]

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(_race, tag) for tag in range(2)]
            claimed_ids = {f.result(timeout=30) for f in futures}  # 失败在此传播
        assert claimed_ids == {candidate_fmt.format(base=base, n=1),
                               candidate_fmt.format(base=base, n=2)}  # 恰一赢家 + 专属候选
        assert all(re.fullmatch(id_pattern, rid) for rid in claimed_ids)
        for rid in claimed_ids:
            assert (svc.get_report_dir() / f"{rid}.md").exists()

    @pytest.mark.parametrize("module_name,dir_name,base,candidate_fmt,id_pattern", _SEAMS)
    def test_db_probe_failure_cleans_reservation_and_keeps_old_id(
        self, module_name: str, dir_name: str, base: str, candidate_fmt: str,
        id_pattern: str, tmp_path: Path, tmp_db: Any, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """查库故障（真实隔离 SQLite 定向 SELECT 失败）：strict 预占探测清理
        本请求预占并抛窄安全异常，仅剩记录的旧 ID 不被当空闲抢占；故障解除后
        历史原样、claim 恢复且旧 ID 仍被占用 guard 跳过（issue #159 边界缺口
        返修——吞错契约会让旧 ID 被抢占，旧链接在 INSERT 拒绝前短暂看到新正文）。"""
        from sqlalchemy import event

        svc = importlib.import_module(module_name)
        monkeypatch.setattr(svc, "_REPORT_DIR", tmp_path / dir_name)
        kind = "financial" if "financial" in module_name else "sector"
        save = getattr(tmp_db, f"save_{kind}_analysis_report")
        read = getattr(tmp_db, f"get_{kind}_analysis_report")
        old_rid = candidate_fmt.format(base=base, n=7)  # 固定候选 = 实际存在的旧 ID
        assert re.fullmatch(id_pattern, old_rid)  # 候选与生产 ID 形状一致
        md_path = svc.get_report_dir() / f"{old_rid}.md"  # 仅剩记录：直接登记缺失路径
        assert save({  # 两表 save 均逐字段 record.get，超集字段无害
            "id": old_rid, "stock_code": "600519", "stock_name": "样本",
            "md_path": str(md_path), "health_score": 70.0,
            "sector_score": None, "analysis_json": "{}",
        })
        bystander = svc.get_report_dir() / "bystander.md"
        bystander.write_text("他人存档", encoding="utf-8")
        # 首次故障调用消耗首个 7；恢复调用重试同一旧 ID 证明占用 guard 跳过
        ints = iter([7, 7, 8])
        monkeypatch.setattr(svc, "uuid4", lambda: SimpleNamespace(int=next(ints)))

        def select_fails_once(
            conn: Any, cursor: Any, statement: str, parameters: Any,
            context: Any, executemany: Any,
        ) -> None:
            assert statement.startswith("SELECT"), statement
            cursor.execute("SELECT * FROM probe_missing_table")

        event.listen(tmp_db._engine, "before_cursor_execute",
                     select_fails_once, once=True)
        with pytest.raises(RuntimeError) as excinfo:
            svc._claim_report_file(base)
        # 窄且安全的异常消息（财务生成 API 反射异常文本，不得带 SQL/路径）；
        # 底层真实 SQLite SELECT 失败保留为 cause
        assert "无法安全分配存档 ID" in str(excinfo.value)
        assert "probe_missing_table" not in str(excinfo.value)
        assert "no such table" in str(excinfo.value.__cause__)
        # 仅清理本次预占：旧 ID 预占文件已清、他人文件不动
        assert not (svc.get_report_dir() / f"{old_rid}.md").exists()
        assert bystander.read_text(encoding="utf-8") == "他人存档"
        # 故障解除后历史仍旧：仅剩记录的旧记录原样可读、登记路径未被顶替
        row = read(old_rid)
        assert row is not None and row["md_path"] == str(md_path)
        # 其它调用终态保持：claim 恢复，旧 ID 仍被占用 guard 跳过
        claimed = svc._claim_report_file(base)
        assert claimed is not None and claimed[0] == candidate_fmt.format(base=base, n=8)
        claimed[1].unlink(missing_ok=True)
