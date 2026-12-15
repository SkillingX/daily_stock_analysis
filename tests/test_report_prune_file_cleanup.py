# -*- coding: utf-8 -*-
"""#149 超额清理跨层回归（政策排雷 / 供应链共用验收）。

真实临时 SQLite 文件库 + 真实临时报告文件，stub 只落在模型执行器边界
（`_get_executor`）与产物目录；数据库选取、写事务、文件删除、报告回读
均走真实路径。覆盖：上限关闭 / 未超额 / 恰好达上限、同创建时间跨边界、
空 / 缺失 PDF、单文件 OSError 续跑、先提交后删文件（独立连接观测）、
剪枝事务回滚。

上限为测试值：政策排雷覆盖 `get_config`，供应链覆盖模块常量 `_MAX_REPORTS`
（沿用现有生产配置入口，不新增配置项）。
"""

from __future__ import annotations

import errno
import logging
import sqlite3
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Set
from unittest.mock import patch

import pytest

from src.services import policy_minesweeper_service as policy_mod
from src.services import supply_chain_report_service as supply_mod
from src.storage import DatabaseManager

MARKDOWN = "# prune fixture"
PDF_BYTES = b"%PDF-1.4 prune fixture"

# 4 条种子记录：最旧 1 条、同创建时间 2 条（跨保留边界）、最新 1 条
SEED_YEARS = {
    "seed-oldest": 2000,
    "seed-tie-a": 2001,
    "seed-tie-b": 2001,
    "seed-newer": 2002,
}

_RUN_COUNTER = [0]

_RESULT = SimpleNamespace(
    success=True,
    status="success",
    markdown=MARKDOWN,
    content=MARKDOWN,
    error=None,
    alpha_ok=True,
    beta_ok=True,
    omega_ok=True,
    total_steps=1,
    total_tokens=1,
    provider="offline fixture",
)


class _Outcome:
    """归档运行结束后，在夹具仍存活时记录的实际文件与回读结果。"""

    def __init__(self) -> None:
        self.output: Dict[str, Any] = {}
        self.remaining: Set[str] = set()
        self.attempts: List[Path] = []
        self.first_committed_rows: Optional[Set[str]] = None
        self.failed_path: Optional[Path] = None
        # 各报告 id（含新生成报告）经 service.get_report 的正文回读
        self.readback: Dict[str, Optional[str]] = {}
        # 各种子记录的实际文件存在性
        self.md_exists: Dict[str, bool] = {}
        self.pdf_exists: Dict[str, bool] = {}


def _archive(
    kind: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    limit: int,
    fail_first_unlink: bool = False,
    blank_pdf: Optional[str] = None,
    missing_pdf: Optional[str] = None,
    reject_prune: bool = False,
) -> _Outcome:
    """从正常归档入口生成一份报告并触发超额清理，记录实际可观测结果。"""
    is_policy = kind == "policy"
    module = policy_mod if is_policy else supply_mod
    table = "policy_minesweeper_reports" if is_policy else "supply_chain_reports"
    run_dir = tmp_path / f"run-{_RUN_COUNTER[0]}"
    _RUN_COUNTER[0] += 1
    root = run_dir / "reports"
    root.mkdir(parents=True)
    db_file = run_dir / "reports.sqlite"
    out = _Outcome()

    DatabaseManager.reset_instance()
    try:
        db = DatabaseManager(db_url=f"sqlite:///{db_file}")
        monkeypatch.setattr(
            module,
            "_get_executor",
            lambda: SimpleNamespace(
                generate=lambda **_: _RESULT, chat=lambda **_: _RESULT
            ),
        )
        monkeypatch.setattr(
            module,
            "_POLICY_MINESWEEPER_DIR" if is_policy else "_SUPPLY_CHAIN_DIR",
            root,
        )
        if is_policy:
            monkeypatch.setattr(
                module,
                "get_config",
                lambda: SimpleNamespace(policy_minesweeper_max_reports=limit),
            )
            service: Any = policy_mod.PolicyMinesweeperService()
            args: Any = ("600519", "fixture")
            save = db.save_policy_minesweeper_report
            set_pdf = db.set_policy_minesweeper_pdf_path
            fields: Dict[str, Any] = {
                "stock_code": "600519",
                "stock_name": "fixture",
            }
        else:
            monkeypatch.setattr(module, "_MAX_REPORTS", limit)
            service = supply_mod.SupplyChainReportService()
            args = ("fixture topic",)
            save = db.save_supply_chain_report
            set_pdf = db.set_supply_chain_pdf_path
            fields = {"topic": "fixture", "research_hint": None}

        for report_id in SEED_YEARS:
            md = root / f"{report_id}.md"
            md.write_text(report_id, encoding="utf-8")
            assert save(
                report_id=report_id,
                md_path=str(md),
                status="success",
                **fields,
            )
            if report_id != missing_pdf:
                md.with_suffix(".pdf").write_bytes(PDF_BYTES)
            if report_id != blank_pdf:
                assert set_pdf(report_id, str(md.with_suffix(".pdf")))

        with closing(sqlite3.connect(db_file)) as reader, reader:
            reader.executemany(
                f"UPDATE {table} SET created_at = ? WHERE id = ?",
                [
                    (f"{year}-01-01 00:00:00", rid)
                    for rid, year in SEED_YEARS.items()
                ],
            )
            if reject_prune:
                reader.execute(
                    f"CREATE TRIGGER reject_prune AFTER DELETE ON {table} "
                    "BEGIN SELECT RAISE(ABORT, 'forced prune rollback'); END"
                )

        real_unlink = Path.unlink

        def observe_unlink(path: Path, *a: object, **kw: object) -> None:
            if path.parent == root and path.stem in SEED_YEARS:
                out.attempts.append(path)
                if out.first_committed_rows is None:
                    with closing(sqlite3.connect(db_file)) as reader:
                        out.first_committed_rows = {
                            row[0]
                            for row in reader.execute(f"SELECT id FROM {table}")
                        }
                if fail_first_unlink and out.failed_path is None:
                    out.failed_path = path
                    raise PermissionError(
                        errno.EACCES,
                        "injected unlink failure",
                        str(path),
                    )
            real_unlink(path, *a, **kw)

        progress: List[Dict[str, Any]] = []
        with patch.object(Path, "unlink", new=observe_unlink):
            out.output = service.generate_report(
                *args, progress_callback=progress.append
            )
        assert progress and progress[-1].get("type") == "done"

        new_id = out.output["report_id"]
        with closing(sqlite3.connect(db_file)) as reader:
            out.remaining = {
                row[0] for row in reader.execute(f"SELECT id FROM {table}")
            }
        # 在夹具存活期间逐条回读（含新生成报告），并记录实际文件存在性
        for report_id in (*SEED_YEARS, new_id):
            record = service.get_report(report_id)
            out.readback[report_id] = None if record is None else record["markdown"]
        out.md_exists = {
            rid: (root / f"{rid}.md").exists() for rid in SEED_YEARS
        }
        out.pdf_exists = {
            rid: (root / f"{rid}.pdf").exists() for rid in SEED_YEARS
        }
    finally:
        DatabaseManager.reset_instance()

    return out


def _assert_survivors_readable(out: _Outcome, survivors: Set[str]) -> None:
    for rid in survivors:
        assert out.readback[rid] == rid
        assert out.md_exists[rid] and out.pdf_exists[rid]


KINDS = pytest.mark.parametrize("kind", ["policy", "supply"])


@KINDS
def test_no_prune_keeps_records_files_and_readback(
    kind: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 上限关闭（0）、未超额（6）、恰好达上限（5）均不触发清理
    for limit in (0, len(SEED_YEARS) + 2, len(SEED_YEARS) + 1):
        out = _archive(kind, tmp_path, monkeypatch, limit=limit)
        assert set(SEED_YEARS) <= out.remaining
        assert out.attempts == []
        _assert_survivors_readable(out, set(SEED_YEARS))
        new_id = out.output["report_id"]
        assert new_id in out.remaining
        assert out.readback[new_id] == MARKDOWN


@KINDS
def test_over_limit_prunes_oldest_and_tie_split_by_db_selection(
    kind: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 上限 3（种子 4 条 + 新报告 = 5 → 删 2 条最旧：oldest + tie 之一）
    out = _archive(kind, tmp_path, monkeypatch, limit=3)
    deleted = set(SEED_YEARS) - out.remaining
    assert len(deleted) == 2
    assert "seed-oldest" in deleted and "seed-newer" not in deleted
    assert len({"seed-tie-a", "seed-tie-b"} & deleted) == 1
    new_id = out.output["report_id"]
    assert new_id in out.remaining
    # 文件系统与回读跟随数据库的实际选取结果
    for rid in deleted:
        assert out.readback[rid] is None
        assert not out.md_exists[rid] and not out.pdf_exists[rid]
    _assert_survivors_readable(out, set(SEED_YEARS) - deleted)
    assert out.readback[new_id] == MARKDOWN
    assert {p.stem for p in out.attempts} == deleted


@KINDS
def test_commit_before_unlink_observable_from_separate_connection(
    kind: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = _archive(kind, tmp_path, monkeypatch, limit=3)
    assert out.attempts, "超额场景必须发生文件清理"
    assert out.first_committed_rows is not None
    # 首次删文件时，独立连接已看不到被删记录（先提交后清理）
    assert out.first_committed_rows == out.remaining
    assert out.attempts[0].stem not in out.first_committed_rows


@KINDS
def test_blank_and_missing_pdf_cleanup_continues(
    kind: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 上限 2：删 3 条 = oldest + 两条同时间 tie
    out = _archive(
        kind,
        tmp_path,
        monkeypatch,
        limit=2,
        blank_pdf="seed-tie-a",  # pdf_path 为空
        missing_pdf="seed-tie-b",  # pdf 文件已缺失
    )
    deleted = set(SEED_YEARS) - out.remaining
    assert deleted == {"seed-oldest", "seed-tie-a", "seed-tie-b"}
    # 被删记录的 md 全部删除；空 pdf_path 的 PDF 文件不参与清理（残留孤儿），
    # 缺失文件的 unlink 走 missing_ok 无操作，其余照常删除
    assert all(not out.md_exists[rid] for rid in deleted)
    assert out.pdf_exists == {
        "seed-oldest": False,
        "seed-tie-a": True,
        "seed-tie-b": False,
        "seed-newer": True,
    }
    pdf_attempts = {p.name for p in out.attempts if p.suffix == ".pdf"}
    assert "seed-tie-a.pdf" not in pdf_attempts
    assert "seed-tie-b.pdf" in pdf_attempts
    for rid in deleted:
        assert out.readback[rid] is None
    _assert_survivors_readable(out, {"seed-newer"})
    new_id = out.output["report_id"]
    assert out.readback[new_id] == MARKDOWN


@KINDS
def test_unlink_oserror_continues_batch_and_warns(
    kind: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog
) -> None:
    with caplog.at_level(logging.WARNING):
        out = _archive(
            kind, tmp_path, monkeypatch, limit=2, fail_first_unlink=True
        )
    assert out.failed_path is not None
    assert out.attempts[0] == out.failed_path
    # 记录删除与报告交付仍成立
    deleted = set(SEED_YEARS) - out.remaining
    assert deleted == {"seed-oldest", "seed-tie-a", "seed-tie-b"}
    new_id = out.output["report_id"]
    assert out.output["status"] == "success" and new_id in out.remaining
    # 同一报告的其余文件与本批其余文件继续处理
    rest = out.attempts[1:]
    assert any(p.stem == out.failed_path.stem for p in rest)
    assert any(p.stem != out.failed_path.stem for p in rest)
    # 唯一残留的实际产物是注入失败的那个文件，其余可清理文件（含其
    # 同报告兄弟文件）均已删除
    for rid in deleted:
        assert out.md_exists[rid] == (
            rid == out.failed_path.stem and out.failed_path.suffix == ".md"
        )
        assert out.pdf_exists[rid] == (
            rid == out.failed_path.stem and out.failed_path.suffix == ".pdf"
        )
    for rid in deleted:
        assert out.readback[rid] is None
    _assert_survivors_readable(out, {"seed-newer"})
    assert out.readback[new_id] == MARKDOWN
    # 警告标明报告类型和失败路径
    tag = "PolicyMinesweeper" if kind == "policy" else "SupplyChainReport"
    assert any(
        tag in r.getMessage() and str(out.failed_path) in r.getMessage()
        for r in caplog.records
        if r.levelno >= logging.WARNING
    )


@KINDS
def test_prune_rollback_keeps_candidates_and_delivers_report(
    kind: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog
) -> None:
    with caplog.at_level(logging.WARNING):
        out = _archive(kind, tmp_path, monkeypatch, limit=2, reject_prune=True)
    # 剪枝事务失败 → 候选记录与文件全部保留，新归档报告仍可交付
    assert set(SEED_YEARS) <= out.remaining
    assert out.attempts == []
    _assert_survivors_readable(out, set(SEED_YEARS))
    new_id = out.output["report_id"]
    assert new_id in out.remaining
    assert out.readback[new_id] == MARKDOWN
    assert any(
        "forced prune rollback" in r.getMessage() for r in caplog.records
    )
