# -*- coding: utf-8 -*-
"""#149 超额清理跨层回归（政策排雷 / 供应链共用验收）。

真实临时 SQLite 文件库 + 真实临时报告文件，stub 只落在模型执行器边界
（`_get_executor`）与产物目录；数据库选取、写事务、文件删除、报告回读
均走真实路径。上限为测试值，沿用现有生产配置入口，不新增配置项。
"""

from __future__ import annotations

import errno
import logging
import sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Iterator, NamedTuple, Optional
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

# 场景 -> (上限, 预期删除种子数)；其余开关单独列出
SCENARIOS: dict[str, tuple[int, int]] = {
    "disabled": (0, 0),
    "below": (len(SEED_YEARS) + 2, 0),
    "exact": (len(SEED_YEARS) + 1, 0),
    "over_limit_prunes_oldest": (3, 2),
    "rollback": (2, 0),
    "blank_and_missing": (2, 3),
    "unlink_oserror": (2, 3),
}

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


def _table_rows(db_file: Path, table: str) -> frozenset[str]:
    with closing(sqlite3.connect(db_file)) as reader:
        return frozenset(row[0] for row in reader.execute(f"SELECT id FROM {table}"))


class ArchiveSetup(NamedTuple):
    table: str
    service: Any
    root: Path
    db_file: Path
    args: tuple[Any, ...]


@pytest.fixture
def setup_archive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Callable[[str, int], ArchiveSetup]]:
    """按服务类型准备种子库与文件；无论用例结果如何都复位 DatabaseManager。"""

    def _setup(kind: str, limit: int) -> ArchiveSetup:
        is_policy = kind == "policy"
        module = policy_mod if is_policy else supply_mod
        table = "policy_minesweeper_reports" if is_policy else "supply_chain_reports"
        root = tmp_path / "archive" / "reports"
        root.mkdir(parents=True)
        db_file = root.parent / "reports.sqlite"

        DatabaseManager.reset_instance()
        db = DatabaseManager(db_url=f"sqlite:///{db_file}")
        monkeypatch.setattr(
            module,
            "_get_executor",
            lambda: SimpleNamespace(generate=lambda **_: _RESULT, chat=lambda **_: _RESULT),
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
            service = policy_mod.PolicyMinesweeperService()
            args: tuple[Any, ...] = ("600519", "fixture")
            fields: dict[str, Any] = {"stock_code": "600519", "stock_name": "fixture"}
            save = db.save_policy_minesweeper_report
            set_pdf = db.set_policy_minesweeper_pdf_path
        else:
            monkeypatch.setattr(module, "_MAX_REPORTS", limit)
            service = supply_mod.SupplyChainReportService()
            args = ("fixture topic",)
            fields = {"topic": "fixture", "research_hint": None}
            save = db.save_supply_chain_report
            set_pdf = db.set_supply_chain_pdf_path

        for report_id in SEED_YEARS:
            md = root / f"{report_id}.md"
            md.write_text(report_id, encoding="utf-8")
            assert save(report_id=report_id, md_path=str(md), status="success", **fields)
            md.with_suffix(".pdf").write_bytes(PDF_BYTES)
            assert set_pdf(report_id, str(md.with_suffix(".pdf")))
        return ArchiveSetup(table, service, root, db_file, args)

    try:
        yield _setup
    finally:
        DatabaseManager.reset_instance()


@pytest.mark.parametrize("kind", ["policy", "supply"])
@pytest.mark.parametrize("scenario", SCENARIOS)
def test_prune_scenario_matrix(
    kind: str,
    scenario: str,
    setup_archive: Callable[[str, int], ArchiveSetup],
    caplog: pytest.LogCaptureFixture,
) -> None:
    limit, expect_deleted = SCENARIOS[scenario]
    rollback = scenario == "rollback"
    blank_pdf = "seed-tie-a" if scenario == "blank_and_missing" else None
    missing_pdf = "seed-tie-b" if scenario == "blank_and_missing" else None
    fail_first_unlink = scenario == "unlink_oserror"
    table, service, root, db_file, args = setup_archive(kind, limit)

    # 回写创建时间：最旧 1 条、同时间 tie 2 条、最新 1 条
    with closing(sqlite3.connect(db_file)) as reader, reader:
        reader.executemany(
            f"UPDATE {table} SET created_at = ? WHERE id = ?",
            [(f"{year}-01-01 00:00:00", rid) for rid, year in SEED_YEARS.items()],
        )
        if rollback:  # 仅回滚场景注入删除触发器（FAIL 在已删行后中断语句，
            # 已删行只能靠 _run_write_transaction 的应用层回滚恢复）
            reader.execute(
                f"CREATE TRIGGER reject_prune AFTER DELETE ON {table} "
                "BEGIN SELECT RAISE(FAIL, 'forced prune rollback'); END"
            )
    if blank_pdf:  # pdf_path 置 NULL（模拟字段为空，文件保留为孤儿）
        with closing(sqlite3.connect(db_file)) as writer, writer:
            writer.execute(f"UPDATE {table} SET pdf_path = NULL WHERE id = ?", (blank_pdf,))
    if missing_pdf:  # pdf 文件已缺失
        (root / f"{missing_pdf}.pdf").unlink()

    attempts: list[Path] = []
    first_remaining: frozenset[str] | None = None
    failed_path: Path | None = None
    real_unlink = Path.unlink  # 运行时获取，外层探针补丁可正确委托

    def observe_unlink(path: Path, *a: object, **kw: object) -> None:
        nonlocal first_remaining, failed_path
        if path.parent == root and path.stem in SEED_YEARS:
            attempts.append(path)
            if first_remaining is None:  # 独立连接验证先提交后删文件
                first_remaining = _table_rows(db_file, table)
                assert path.stem not in first_remaining, "unlink preceded commit"
            if fail_first_unlink and failed_path is None:
                failed_path = path
                raise PermissionError(errno.EACCES, "injected unlink failure", str(path))
        real_unlink(path, *a, **kw)

    # 透明包装真实 prune 方法：调用原实现并捕获返回的路径列表（不 mock 数据库/文件系统）
    pruned_paths: list[dict[str, Optional[str]]] = []
    prune_name = (
        "prune_policy_minesweeper_reports"
        if kind == "policy"
        else "prune_supply_chain_reports"
    )
    original_prune = getattr(DatabaseManager, prune_name)

    def capture_prune(db_self: DatabaseManager, max_reports: int) -> object:
        result = original_prune(db_self, max_reports)
        pruned_paths.extend(result)
        return result

    progress: list[dict[str, object]] = []
    with caplog.at_level(logging.WARNING), patch.object(
        Path, "unlink", new=observe_unlink
    ), patch.object(DatabaseManager, prune_name, capture_prune):
        output = service.generate_report(*args, progress_callback=progress.append)

    new_id = output["report_id"]
    assert output["status"] == "success" and output["markdown"] == MARKDOWN
    assert progress[-1]["type"] == "done" and progress[-1]["report_id"] == new_id
    assert service.get_report(new_id)["markdown"] == MARKDOWN

    remaining = _table_rows(db_file, table)
    deleted = frozenset(SEED_YEARS) - remaining
    assert len(deleted) == expect_deleted and new_id in remaining
    if expect_deleted == 3:  # limit=2：恰删最旧与两条 tie，不误删 seed-newer
        assert deleted == {"seed-oldest", "seed-tie-a", "seed-tie-b"}
    if scenario == "over_limit_prunes_oldest":  # 删最旧：oldest + tie 之一
        assert "seed-oldest" in deleted and "seed-newer" not in deleted
        assert len({"seed-tie-a", "seed-tie-b"} & deleted) == 1
    if deleted:
        # 首次删文件时独立连接已看不到被删记录，且与最终状态一致
        assert first_remaining == remaining
    else:
        assert not attempts, "cleanup ran without a committed prune"
    assert {p.stem for p in attempts} == deleted
    # prune 实际返回值：数量（含多重性）与每个被删 id 的 (md, pdf) 路径对一致；
    # 空字段 PDF 返回 NULL；缺失 PDF 文件的路径仍被返回。顺序按既有契约不校验。
    expected_pairs = Counter(
        (
            str(root / f"{rid}.md"),
            None if rid == blank_pdf else str(root / f"{rid}.pdf"),
        )
        for rid in deleted
    )
    assert len(pruned_paths) == expect_deleted
    actual_pairs = Counter(
        (paths["md_path"], paths["pdf_path"]) for paths in pruned_paths
    )
    assert actual_pairs == expected_pairs
    if blank_pdf:  # 空字段 PDF 不进入删除尝试；缺失文件的 PDF 仍被静默尝试
        assert root / f"{blank_pdf}.pdf" not in attempts
        assert root / f"{missing_pdf}.pdf" in attempts

    # 各报告 id 的记录回读与 md/pdf 文件终态
    for report_id in SEED_YEARS:
        md = root / f"{report_id}.md"
        pdf = md.with_suffix(".pdf")
        record = service.get_report(report_id)
        if report_id in remaining:
            assert record is not None and record["markdown"] == report_id
            assert md.is_file() and pdf.read_bytes() == PDF_BYTES
        else:
            assert record is None
            # 空字段 PDF 是残留孤儿；其余仅注入失败的那个文件保留
            assert md.exists() == (md == failed_path)
            assert pdf.exists() == (report_id == blank_pdf or pdf == failed_path)

    cleanup_loggers = (policy_mod.__name__, supply_mod.__name__)
    warnings = [
        r
        for r in caplog.records
        if r.levelno >= logging.WARNING and r.name.startswith(cleanup_loggers)
    ]
    if rollback:  # 注入的剪枝失败按错误契约记录
        assert any("forced prune rollback" in r.getMessage() for r in caplog.records)
    elif scenario == "unlink_oserror":
        tag = "PolicyMinesweeper" if kind == "policy" else "SupplyChainReport"
        failed = attempts[0]
        assert failed_path == failed  # 注入失败的正是首个清理目标
        # 同一报告的其余文件与本批其余文件继续处理
        assert any(p.stem == failed.stem for p in attempts[1:])
        assert any(p.stem != failed.stem for p in attempts[1:])
        # 告警恰好为 WARNING 级别，且标明报告类型与失败路径
        assert any(
            r.levelno == logging.WARNING
            and tag in r.getMessage()
            and str(failed) in r.getMessage()
            for r in warnings
        )
    else:
        assert not warnings, "unexpected cleanup warnings"
