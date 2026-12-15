# -*- coding: utf-8 -*-
"""两条普通 PDF 下载路由的共享行为回归（issue #143）。

政策排雷 / 供应链报告共用 ``src/services/report_pdf.get_or_render_pdf``：
- 挂真实 ``api.v1.router.router``（前缀 ``/api/v1``），真实 SQLite 文件库 +
  真实临时报告文件，仅替换渲染器（记录精确 ``(markdown, output_path)`` 并写
  真实 PDF 字节）；
- 断言精确渲染次数：首次生成 1 次、缓存复用 0 次、PDF 文件被删且 DB 中
  已回填的路径过期后重新生成并覆盖为正确路径；
- 覆盖单股 / 主题文件名、渲染器收到 Markdown 原文；
- 紧凑失败组：渲染器不可导入时缓存仍可下载；Markdown 缺失 / 渲染失败时
  不回写元数据；
- policy 路由 root guard（root 外路径 404；supply_chain 已有
  ``test_supply_chain_report_api`` 覆盖，不重复）。
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Iterator, List, Tuple
from urllib.parse import unquote

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.storage import DatabaseManager

RenderCalls = List[Tuple[str, str]]


@pytest.fixture
def render_calls(monkeypatch: pytest.MonkeyPatch) -> RenderCalls:
    """替换共享渲染器：记录精确 (markdown_text, output_path) 并写真实 PDF 字节。"""
    calls: RenderCalls = []

    def _fake_render(markdown_text: str, output_path: str) -> str:
        calls.append((markdown_text, output_path))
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


@pytest.fixture
def client(
    tmp_path: Path, file_db: DatabaseManager, monkeypatch: pytest.MonkeyPatch
) -> TestClient:
    """真实 api.v1.router 挂 /api/v1；报告目录指向临时目录。"""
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
    app = FastAPI()
    from api.v1.router import router as api_v1_router

    app.include_router(api_v1_router, prefix="/api/v1")
    return TestClient(app)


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


def _assert_pdf_response(resp: httpx.Response) -> None:
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "application/pdf"
    assert resp.content.startswith(b"%PDF-1.4")
    # 禁止浏览器/中间层缓存（docs/pdf-generation-unification-plan.md §6.5）
    assert resp.headers["cache-control"] == "no-store, no-cache, must-revalidate"
    assert resp.headers["pragma"] == "no-cache"
    assert resp.headers["expires"] == "0"


# 三类报告：政策排雷 / 供应链单股 / 供应链主题（URL、落库与文件名断言）。
LIFECYCLE_CASES = [
    ("policy", "002957_202606301200", "policy_minesweeper", "科瑞技术（002957）政策与公告排雷报告", False),
    ("sc_stock", "sc_202606301200", "supply_chain", "贵州茅台（600519）供应链分析报告", True),
    ("sc_topic", "sc_202606301201", "supply_chain", "光模块产业链供应链分析报告", False),
]


def _pdf_url(kind: str, report_id: str) -> str:
    prefix = "policy-minesweeper" if kind == "policy" else "supply-chain"
    return f"/api/v1/{prefix}/reports/{report_id}/pdf"


class TestPdfLifecycle:
    @pytest.mark.parametrize("kind,report_id,dirname,filename_frag,with_stock", LIFECYCLE_CASES)
    def test_generate_cache_regenerate_lifecycle(
        self,
        client: TestClient,
        file_db: DatabaseManager,
        render_calls: RenderCalls,
        tmp_path: Path,
        kind: str,
        report_id: str,
        dirname: str,
        filename_frag: str,
        with_stock: bool,
    ) -> None:
        md_text = "# 报告正文\n\n内容"
        md_file = tmp_path / dirname / f"{report_id}.md"
        md_file.write_text(md_text, encoding="utf-8")
        if kind == "policy":
            _save_policy(file_db, md_file, report_id)
            get_report = file_db.get_policy_minesweeper_report
            set_pdf_path = file_db.set_policy_minesweeper_pdf_path
        else:
            _save_supply_chain(file_db, md_file, report_id, with_stock=with_stock)
            get_report = file_db.get_supply_chain_report
            set_pdf_path = file_db.set_supply_chain_pdf_path
        pdf_file = md_file.with_suffix(".pdf")
        url = _pdf_url(kind, report_id)

        # 首次请求：按 Markdown 生成，渲染 1 次，路径回写持久化，业务文件名正确
        resp = client.get(url)
        _assert_pdf_response(resp)
        filename = unquote(resp.headers["content-disposition"])
        assert filename_frag in filename and ".pdf" in filename
        assert len(render_calls) == 1
        assert pdf_file.exists()
        rec = get_report(report_id)
        assert rec is not None and rec.pdf_path == str(pdf_file)

        # 第二次请求：直接复用已生成 PDF，不重渲染
        _assert_pdf_response(client.get(url))
        assert len(render_calls) == 1

        # PDF 文件被删且 DB 路径已过期（种子为另一个不存在的路径）：
        # 重新生成并覆盖回写为正确路径
        stale = str(tmp_path / "stale" / f"{report_id}.pdf")
        assert set_pdf_path(report_id, stale)
        pdf_file.unlink()
        _assert_pdf_response(client.get(url))
        assert len(render_calls) == 2
        assert pdf_file.exists()
        rec = get_report(report_id)
        assert rec is not None and rec.pdf_path == str(pdf_file)

        # 渲染器收到的始终是 .md 原文（未改动、未预处理）
        assert render_calls == [(md_text, str(pdf_file)), (md_text, str(pdf_file))]
        assert md_file.read_text(encoding="utf-8") == md_text


class TestPdfFailurePaths:
    def test_cached_pdf_downloadable_when_renderer_import_fails(
        self,
        client: TestClient,
        file_db: DatabaseManager,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """渲染器不可导入：已缓存 PDF 仍可下载（缓存命中先于惰性导入）。"""
        report_id = "002957_202606301300"
        md_file = tmp_path / "policy_minesweeper" / f"{report_id}.md"
        md_file.write_text("# x", encoding="utf-8")
        _save_policy(file_db, md_file, report_id)
        cached = md_file.with_suffix(".pdf")
        cached.write_bytes(b"%PDF-1.4\ncached\n")
        assert file_db.set_policy_minesweeper_pdf_path(report_id, str(cached))

        monkeypatch.setitem(sys.modules, "src.md2pdf", None)
        resp = client.get(_pdf_url("policy", report_id))
        assert resp.status_code == 200
        assert resp.content == b"%PDF-1.4\ncached\n"

        # 缓存文件被删后：仍不可渲染（导入持续失败）→ 404，DB 路径原样保留
        cached.unlink()
        assert client.get(_pdf_url("policy", report_id)).status_code == 404
        rec = file_db.get_policy_minesweeper_report(report_id)
        assert rec is not None and rec.pdf_path == str(cached)

    def test_absent_markdown_and_failed_render_keep_stored_path(
        self,
        client: TestClient,
        file_db: DatabaseManager,
        render_calls: RenderCalls,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Markdown 缺失 / 渲染失败：不回写元数据，DB 中已存路径原样保留。"""
        # 场景 1：md 文件不存在
        report_id = "002957_202606301400"
        md_file = tmp_path / "policy_minesweeper" / f"{report_id}.md"
        _save_policy(file_db, md_file, report_id)  # 只落库，不写文件
        stale = str(tmp_path / "gone.pdf")
        assert file_db.set_policy_minesweeper_pdf_path(report_id, stale)
        assert client.get(_pdf_url("policy", report_id)).status_code == 404
        assert len(render_calls) == 0
        rec = file_db.get_policy_minesweeper_report(report_id)
        assert rec is not None and rec.pdf_path == stale

        # 场景 2：渲染失败（返回 None）
        report_id2 = "sc_202606301400"
        md_file2 = tmp_path / "supply_chain" / f"{report_id2}.md"
        md_file2.write_text("# x", encoding="utf-8")
        _save_supply_chain(file_db, md_file2, report_id2, with_stock=True)
        stale2 = str(tmp_path / "gone2.pdf")
        assert file_db.set_supply_chain_pdf_path(report_id2, stale2)
        monkeypatch.setattr("src.md2pdf.markdown_to_pdf_file", lambda _md, _out: None)
        assert client.get(_pdf_url("sc_stock", report_id2)).status_code == 404
        rec2 = file_db.get_supply_chain_report(report_id2)
        assert rec2 is not None and rec2.pdf_path == stale2

    def test_policy_pdf_outside_root_rejected(
        self, client: TestClient, file_db: DatabaseManager, tmp_path: Path
    ) -> None:
        """policy root guard：缓存命中的文件在报告目录外 → 404。"""
        report_id = "002957_202606301500"
        md_file = tmp_path / "policy_minesweeper" / f"{report_id}.md"
        md_file.write_text("# x", encoding="utf-8")
        _save_policy(file_db, md_file, report_id)
        outside = tmp_path / "outside.pdf"
        outside.write_bytes(b"%PDF-1.4\noutside\n")
        assert file_db.set_policy_minesweeper_pdf_path(report_id, str(outside))

        resp = client.get(_pdf_url("policy", report_id))
        assert resp.status_code == 404
        assert resp.json()["detail"] == "PDF 文件不存在"
