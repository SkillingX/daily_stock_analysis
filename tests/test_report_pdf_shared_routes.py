# -*- coding: utf-8 -*-
"""两条普通 PDF 下载路由的共享行为回归（issue #143）。

政策排雷 / 供应链报告共用一处「缓存检查 → 读 Markdown → 渲染 → 回写路径」：
- 真实 SQLite 文件库 + 真实临时报告文件，仅替换渲染器（计数 + 写真实 PDF 字节）；
- 断言精确渲染次数：首次生成 1 次、缓存复用 0 次、PDF 文件被删后重新生成；
- 覆盖两类报告 ID、单股/主题文件名、PDF media type 与禁止客户端缓存响应头。
"""

from __future__ import annotations

from pathlib import Path
from typing import Iterator
from urllib.parse import unquote

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.storage import DatabaseManager


@pytest.fixture
def render_counter(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """替换共享渲染器：写真实 PDF 字节到目标文件并计数（保持返回路径契约）。"""
    calls: list[int] = []

    def _fake_render(markdown_text: str, output_path: str):
        assert "# " in markdown_text, "渲染器应收到报告 Markdown 原文"
        calls.append(1)
        Path(output_path).write_bytes(b"%PDF-1.4\nfake report pdf\n")
        return output_path

    monkeypatch.setattr("src.md2pdf.markdown_to_pdf_file", _fake_render)
    return calls


@pytest.fixture
def file_db(tmp_path: Path) -> Iterator[DatabaseManager]:
    """真实 SQLite 文件库（非 :memory:），每个测试独立。"""
    DatabaseManager.reset_instance()
    inst = DatabaseManager(db_url=f"sqlite:///{tmp_path / 'reports.db'}")
    yield inst
    DatabaseManager.reset_instance()


def _make_app() -> FastAPI:
    app = FastAPI()
    from api.v1.endpoints.policy_minesweeper import router as policy_router
    from api.v1.endpoints.supply_chain_reports import router as sc_router

    app.include_router(policy_router, prefix="/policy-minesweeper")
    app.include_router(sc_router, prefix="/supply-chain")
    return app


@pytest.fixture
def client(tmp_path: Path, file_db: DatabaseManager, monkeypatch: pytest.MonkeyPatch):
    """两条路由挂同一裸 FastAPI；报告目录指向临时目录。"""
    policy_dir = tmp_path / "policy_minesweeper"
    sc_dir = tmp_path / "supply_chain"
    policy_dir.mkdir()
    sc_dir.mkdir()
    monkeypatch.setattr(
        "src.services.policy_minesweeper_service._POLICY_MINESWEEPER_DIR", policy_dir
    )
    monkeypatch.setattr(
        "src.services.supply_chain_report_service._SUPPLY_CHAIN_DIR", sc_dir
    )
    return TestClient(_make_app())


def _save_policy(db: DatabaseManager, md_file: Path, report_id: str) -> None:
    assert db.save_policy_minesweeper_report(
        report_id=report_id,
        stock_code="002957",
        stock_name="科瑞技术",
        md_path=str(md_file),
        status="success",
    )


def _save_supply_chain(
    db: DatabaseManager, md_file: Path, report_id: str, with_stock: bool
) -> None:
    assert db.save_supply_chain_report(
        report_id=report_id,
        topic="光模块产业链",
        research_hint=None,
        md_path=str(md_file),
        status="success",
        stock_code="600519" if with_stock else None,
        stock_name="贵州茅台" if with_stock else None,
    )


def _assert_pdf_response(resp) -> None:
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "application/pdf"
    assert resp.content.startswith(b"%PDF-1.4")
    # 禁止浏览器/中间层缓存（docs/pdf-generation-unification-plan.md §6.5）
    assert resp.headers["cache-control"] == "no-store, no-cache, must-revalidate"
    assert resp.headers["pragma"] == "no-cache"
    assert resp.headers["expires"] == "0"


class TestPolicyMinesweeperPdfRoute:
    REPORT_ID = "002957_202606301200"

    def test_generate_cache_regenerate_lifecycle(
        self, client, file_db, render_counter, tmp_path
    ):
        md_file = tmp_path / "policy_minesweeper" / f"{self.REPORT_ID}.md"
        md_file.write_text("# 政策与公告排雷报告\n\n正文", encoding="utf-8")
        _save_policy(file_db, md_file, self.REPORT_ID)
        pdf_file = md_file.with_suffix(".pdf")

        # 首次请求：按 Markdown 生成，渲染 1 次，路径回写持久化
        _assert_pdf_response(client.get(f"/policy-minesweeper/reports/{self.REPORT_ID}/pdf"))
        assert len(render_counter) == 1
        assert pdf_file.exists()
        rec = file_db.get_policy_minesweeper_report(self.REPORT_ID)
        assert rec is not None and rec.pdf_path == str(pdf_file)

        # 第二次请求：直接复用已生成 PDF，不重渲染
        _assert_pdf_response(client.get(f"/policy-minesweeper/reports/{self.REPORT_ID}/pdf"))
        assert len(render_counter) == 1

        # 旧 PDF 文件已无：沿用重新生成行为
        pdf_file.unlink()
        _assert_pdf_response(client.get(f"/policy-minesweeper/reports/{self.REPORT_ID}/pdf"))
        assert len(render_counter) == 2
        assert pdf_file.exists()

    def test_download_filename_is_stock_report(
        self, client, file_db, render_counter, tmp_path
    ):
        md_file = tmp_path / "policy_minesweeper" / f"{self.REPORT_ID}.md"
        md_file.write_text("# 政策与公告排雷报告", encoding="utf-8")
        _save_policy(file_db, md_file, self.REPORT_ID)

        resp = client.get(f"/policy-minesweeper/reports/{self.REPORT_ID}/pdf")
        _assert_pdf_response(resp)
        filename = unquote(resp.headers["content-disposition"])
        assert "科瑞技术（002957）政策与公告排雷报告" in filename
        assert ".pdf" in filename


class TestSupplyChainPdfRoute:
    STOCK_ID = "sc_202606301200"
    TOPIC_ID = "sc_202606301201"

    def test_generate_cache_regenerate_lifecycle(
        self, client, file_db, render_counter, tmp_path
    ):
        md_file = tmp_path / "supply_chain" / f"{self.STOCK_ID}.md"
        md_file.write_text("# 供应链分析报告\n\n正文", encoding="utf-8")
        _save_supply_chain(file_db, md_file, self.STOCK_ID, with_stock=True)
        pdf_file = md_file.with_suffix(".pdf")

        _assert_pdf_response(client.get(f"/supply-chain/reports/{self.STOCK_ID}/pdf"))
        assert len(render_counter) == 1
        rec = file_db.get_supply_chain_report(self.STOCK_ID)
        assert rec is not None and rec.pdf_path == str(pdf_file)

        _assert_pdf_response(client.get(f"/supply-chain/reports/{self.STOCK_ID}/pdf"))
        assert len(render_counter) == 1

        pdf_file.unlink()
        _assert_pdf_response(client.get(f"/supply-chain/reports/{self.STOCK_ID}/pdf"))
        assert len(render_counter) == 2

    def test_download_filename_stock_and_topic_branches(
        self, client, file_db, render_counter, tmp_path
    ):
        stock_md = tmp_path / "supply_chain" / f"{self.STOCK_ID}.md"
        stock_md.write_text("# 供应链分析报告", encoding="utf-8")
        _save_supply_chain(file_db, stock_md, self.STOCK_ID, with_stock=True)
        topic_md = tmp_path / "supply_chain" / f"{self.TOPIC_ID}.md"
        topic_md.write_text("# 供应链分析报告", encoding="utf-8")
        _save_supply_chain(file_db, topic_md, self.TOPIC_ID, with_stock=False)

        resp_stock = client.get(f"/supply-chain/reports/{self.STOCK_ID}/pdf")
        _assert_pdf_response(resp_stock)
        assert "贵州茅台（600519）供应链分析报告" in unquote(
            resp_stock.headers["content-disposition"]
        )

        resp_topic = client.get(f"/supply-chain/reports/{self.TOPIC_ID}/pdf")
        _assert_pdf_response(resp_topic)
        assert "光模块产业链供应链分析报告" in unquote(
            resp_topic.headers["content-disposition"]
        )
