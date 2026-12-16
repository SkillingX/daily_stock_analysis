# -*- coding: utf-8 -*-
"""issue #159 单元：财务/板块专项共享的报告文件预占原语。

两入口委托 ``src.services.report_file_claim.claim_report_file``。ID 形状、
候选规则与耗尽日志由各服务持有，既有 #125 测试回归其委托正确性；这里只
补 #125 缺失的面：共享原语的文件冲突重试、重试耗尽、fd 关闭与真实线程
竞态（真实 tmp 文件 + 真实 tmp SQLite），以及两服务 seam 的文件冲突分支。
"""
from __future__ import annotations

import importlib
import os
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
    ):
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
    ):
        """连续 100 个候选全部文件冲突 → 返回 None，不留预占文件。"""
        candidates = [f"fx_20261216090000_{n}" for n in range(100)]
        for rid in candidates:
            (claim_dir / f"{rid}.md").write_text("占用", encoding="utf-8")
        assert _claim(claim_dir, candidates, tmp_db) is None
        assert not (claim_dir / "fx_20261216090000_100.md").exists()

    def test_db_probe_failure_closes_fd_and_cleans_reservation(
        self, claim_dir: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """查库抛错：预占空文件清理、描述符真实关闭（fstat EBADF）、原样上抛。"""
        from src.services.report_file_claim import claim_report_file

        created_fds: List[int] = []
        real_open = os.open

        def tracking_open(path: str, flags: int, *args: Any) -> int:
            fd = real_open(path, flags, *args)
            if flags & os.O_CREAT:
                created_fds.append(fd)
            return fd

        def boom(_rid: str) -> bool:
            raise RuntimeError("db down")

        monkeypatch.setattr(os, "open", tracking_open)
        with pytest.raises(RuntimeError, match="db down"):
            claim_report_file(claim_dir, lambda: "fx_20261216090000_7", boom)
        assert created_fds, "应先经 O_CREAT|O_EXCL 原子独占创建预占文件"
        for fd in created_fds:
            with pytest.raises(OSError):
                os.fstat(fd)  # EBADF：失败路径已关闭描述符，无泄漏
        assert not (claim_dir / "fx_20261216090000_7.md").exists(), "预占文件不留孤儿"

    def test_two_threads_colliding_on_same_candidate(
        self, claim_dir: Path, tmp_db: Any
    ):
        """并发抢同一候选：O_EXCL 仲裁恰一线程独占成功，另一线程换候选，
        两者各得独占文件，互不破坏（真实线程 + 真实文件系统竞态）。"""
        from src.services.report_file_claim import claim_report_file

        contested = "fx_20261216090000_1"
        threads_ready = threading.Barrier(2)

        def _race(tag: int) -> str:
            threads_ready.wait(timeout=8)
            calls = [0]

            def make() -> str:
                calls[0] += 1
                return contested if calls[0] == 1 else f"fx_20261216090000_own{tag}"

            claimed = claim_report_file(
                claim_dir, make,
                lambda rid: tmp_db.get_financial_analysis_report(rid) is not None,
            )
            assert claimed is not None
            return claimed[0]

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(_race, tag) for tag in range(2)]
            claimed_ids = {f.result(timeout=30) for f in futures}  # 失败在此传播
        assert len(claimed_ids) == 2  # 原子独占：不同 ID
        assert contested in claimed_ids  # 恰一请求赢得竞态候选
        for rid in claimed_ids:
            assert (claim_dir / f"{rid}.md").exists()


class TestServiceSeamFileCollision:
    """两服务 seam 的文件冲突分支（委托后候选形状/耗尽路径按服务保留）。"""

    @pytest.mark.parametrize("module_name,dir_name,base,candidate_fmt,id_pattern", _SEAMS)
    def test_file_collision_retries_with_service_id_shape(
        self, module_name: str, dir_name: str, base: str, candidate_fmt: str,
        id_pattern: str,
        tmp_path: Path, tmp_db: Any, monkeypatch: pytest.MonkeyPatch,
    ):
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
        assert tmp_db.get_financial_analysis_report(rid) is None  # 未落库前无记录
