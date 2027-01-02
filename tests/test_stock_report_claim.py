"""政策排雷和深研使用真实共享目录、SQLite，跨进程强制同一分钟生成。"""
from datetime import datetime
import multiprocessing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from src.storage import DatabaseManager


def _generate(kind, directory, label, barrier):
    from src.services import deep_research_service as deep, policy_minesweeper_service as policy

    module = deep if kind == "deep_research" else policy
    db = DatabaseManager(db_url=f"sqlite:///{directory}/archive.db")

    def generate(**kwargs):
        barrier.wait(timeout=40)
        return SimpleNamespace(markdown="# " + label, success=True, status="success", total_tokens=1,
                               total_steps=1, provider="offline", quality_score=80, missing_layers=[],
                               alpha_ok=True, beta_ok=True, omega_ok=True)

    with patch.object(module, "get_db", return_value=db), \
            patch.object(module, "get_" + kind + "_dir", return_value=directory), \
            patch.object(module, "_get_executor", return_value=SimpleNamespace(generate=generate)), \
            patch.object(deep, "get_deep_research_engine", return_value="legacy"), \
            patch.object(module, "datetime", SimpleNamespace(now=lambda: datetime(2026, 12, 2, 12, 0))):
        if module is deep:
            out = deep.DeepResearchService().generate_report("300209", "样本", force_refresh=True)
        else:
            out = policy.PolicyMinesweeperService().generate_report("300209", "样本", horizon=label)
        assert out["report_id"] and Path(out["md_path"]).read_text() == "# " + label


@pytest.mark.parametrize("kind", ["policy_minesweeper", "deep_research"])
def test_same_stock_cross_process(tmp_path, kind):
    DatabaseManager.reset_instance()
    db = DatabaseManager(db_url=f"sqlite:///{tmp_path}/archive.db")
    ctx = multiprocessing.get_context("spawn")
    barrier = ctx.Barrier(2)
    children = [ctx.Process(target=_generate, args=(kind, tmp_path, label, barrier))
                for label in ("short", "medium")]
    try:
        for child in children:
            child.start()
        for child in children:
            child.join(65)
            assert child.exitcode == 0
        lookup = getattr(db, "get_" + kind + "_report")
        paths = list(tmp_path.glob("300209_202612021200_*.md"))
        assert len(paths) == 2
        rows = [lookup(path.stem) for path in paths]
        assert all(len(row.id) <= 64 for row in rows)
        assert {Path(row.md_path).read_text() for row in rows} == {"# short", "# medium"}
        if kind == "policy_minesweeper":
            assert all(Path(row.md_path).read_text() == "# " + row.horizon for row in rows)
        save = getattr(db, "save_" + kind + "_report")
        assert not save(report_id=rows[0].id, stock_code="300209", stock_name="重复", md_path="bad",
                        status="success", **({"horizon": "medium"} if kind == "policy_minesweeper" else {}))
        assert lookup(rows[0].id).md_path == rows[0].md_path
    finally:
        for child in children:
            if child.is_alive():
                child.terminate()
                child.join()
        db._engine.dispose()
        DatabaseManager.reset_instance()


def test_claim_skips_file_and_metadata_collisions(tmp_path, monkeypatch):
    from src.services import report_file_claim as claim

    base = "300209_202612021200"
    first = tmp_path / f"{base}_1.md"
    first.write_text("old")
    values = iter([1, 2, 3])
    monkeypatch.setattr(claim, "uuid4", lambda: SimpleNamespace(int=next(values)))
    rid, path = claim.claim_stock_report(tmp_path, base, {f"{base}_2": True}.get)
    assert rid == f"{base}_3" and path.is_file()
    assert first.read_text() == "old" and not (tmp_path / f"{base}_2.md").exists()


def test_cross_process_deleted_archive_invalidates_cache(tmp_path, monkeypatch):
    from src.services import deep_research_service as deep

    DatabaseManager.reset_instance()
    db = DatabaseManager(db_url=f"sqlite:///{tmp_path}/archive.db")
    monkeypatch.setattr(deep, "get_db", lambda: db)
    monkeypatch.setattr(deep, "_DEEP_RESEARCH_DIR", tmp_path)
    monkeypatch.setattr(deep, "_report_cache", {})
    monkeypatch.setattr(deep, "get_deep_research_engine", lambda: "legacy")
    values = iter(["# old", "# new"])

    def generate(**kwargs):
        return SimpleNamespace(markdown=next(values), status="success", success=True,
                               total_tokens=1, total_steps=1, provider="offline", quality_score=80,
                               missing_layers=[])

    monkeypatch.setattr(deep, "_get_executor", lambda: SimpleNamespace(generate=generate))
    service = deep.DeepResearchService()
    try:
        old = service.generate_report("300209", "样本")
        assert service.generate_report("300209", "样本")["cache_hit"]
        rid = old["report_id"]
        db.delete_deep_research_report(rid)
        Path(old["md_path"]).unlink(missing_ok=True)
        (tmp_path / f"{rid}_dim_business.md").write_text("orphan")
        assert service.get_dim_report(rid, "business") is None
        new = service.generate_report("300209", "样本")
        assert new["report_id"] != rid and new["markdown"] == "# new"
    finally:
        db._engine.dispose()
        DatabaseManager.reset_instance()
