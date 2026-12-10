# -*- coding: utf-8 -*-
"""issue #125 单元：财务/板块专项联动三处共享边界（渲染/拆分/PDF/ensure/存档）。

复用 #124 已验的形态（``test_issue124_specialty_link``），只覆盖 #125 新增面：

1. 模板渲染三专项链接段与「未生成」状态；财务核验表与行业基率行保留主报告；
2. 财务详文可见拆分（发布主文去重、维度子报告保留，与 #124 业务详文同一标记）；
3. PDF 专项链接改写扩展到三个模块路径；
4. 财务/板块 ``ensure_specialty_for_deep_research`` 的预算/取消/存档验证边界；
5. 财务/板块存档 ID 声明式分配：删除后随即生成必然新 ID、仅剩记录的旧 ID
   不覆盖重建；同日候选正文缺失不复用。
"""
from __future__ import annotations

import json
import pathlib
from datetime import datetime
from pathlib import Path
from time import monotonic
from typing import Any, Dict, Optional

import pytest
from unittest.mock import patch

from tests.test_issue124_specialty_link import _payload, fundamentals_env, get_db


# ---------------------------------------------------------------------------
# 渲染：三专项链接段
# ---------------------------------------------------------------------------

def _render_view(
    fund_specialty: Any = None,
    financial_specialty: Any = None,
    sector_specialty: Any = None,
    fundamental_status: str = "ok",
) -> str:
    """经正常 build_view/render_markdown 渲染一份完整视图（最小 dims）。"""
    from src.deep_research_dims.render import build_view, render_markdown
    from src.schemas.deep_research_dims import parse_dim

    def dim(dim_id: str, **extra: Any):
        status = extra.pop("status", "ok")
        return parse_dim(dim_id, _payload(status, dim=dim_id, **extra))

    dims = {
        "signal": dim("signal", rating="中性", confidence="中"),
        "data": dim("data"),
        "intel": dim("intel"),
        "plan": dim("plan"),
        "phase": dim("phase"),
        "history": dim("history"),
        "six_dim": dim("six_dim"),
        "bayesian": dim("bayesian"),
        "conclusion": dim("conclusion"),
        "supply_chain": dim("supply_chain"),
        "scenarios": dim("scenarios"),
        "fundamental": dim("fundamental", status=fundamental_status, data_gaps=["测试缺口"],
                           health_score=72.0),
        "business": dim("business", business_model={"经营模式": "测试模式"},
                        main_products={"产品": "测试产品"}, competitive_position={"行业地位": "行业前列"}),
        "sector": dim("sector"),
        "technical": dim("technical"),
        "capital": dim("capital"),
        "sentiment": dim("sentiment"),
        "us_china": dim("us_china"),
    }
    view = build_view(
        "贵州茅台", "600519", "2026-12-09T12:00:00", [], dims, [],
        report_id="600519_202612091200",
        fund_specialty=fund_specialty,
        financial_specialty=financial_specialty,
        sector_specialty=sector_specialty,
    )
    return render_markdown(view)


_LINKED = {"status": "generated", "report_id": "fa_20261209120000_42",
           "created_at": "2026-12-09T12:00:00"}
_SECTOR_LINKED = {"status": "generated", "report_id": "sa_202612091200_7",
                  "created_at": "2026-12-09T12:00:00"}


class TestThreeSpecialtyRender:
    def test_financial_section_renders_specialty_link(self):
        md = _render_view(financial_specialty=dict(_LINKED))
        assert "(/financial-analysis?report=fa_20261209120000_42)" in md
        assert "财务专项报告" in md

    def test_sector_section_renders_specialty_link(self):
        md = _render_view(sector_specialty=dict(_SECTOR_LINKED))
        assert "(/sector-analysis?report=sa_202612091200_7)" in md
        assert "板块专项报告" in md

    def test_not_generated_states_show_reason(self):
        md = _render_view(
            financial_specialty={"status": "not_generated", "reason": "财务专项生成或存档失败"},
            sector_specialty={"status": "not_generated", "reason": "板块专项预算超时，未生成"},
        )
        assert "📊 财务专项报告：**未生成**（财务专项生成或存档失败）" in md
        assert "📊 板块专项报告：**未生成**（板块专项预算超时，未生成）" in md

    def test_without_specialties_no_lines(self):
        md = _render_view()
        assert "财务专项报告" not in md
        assert "板块专项报告" not in md

    def test_f1_verification_table_stays_in_main_report_when_linked(self):
        """财务核验表（本轮口径证据）不随财务专项关联移出主报告。"""
        md = _render_view(financial_specialty=dict(_LINKED))
        fundamental_section = md.split("<!-- dim:fundamental -->", 1)[1].split("<!-- dim:", 1)[0]
        assert "财务数据" in fundamental_section  # 核验表仍在本节
        assert "行业基率" in fundamental_section  # 板块基率行仍在本节

    def test_sector_line_stays_with_sector_link(self):
        md = _render_view(sector_specialty=dict(_SECTOR_LINKED))
        fundamental_section = md.split("<!-- dim:fundamental -->", 1)[1].split("<!-- dim:", 1)[0]
        assert "板块：" in fundamental_section
        assert "(/sector-analysis?report=" in fundamental_section


class TestFinancialMovableSplit:
    def _linked_render(self) -> str:
        return _render_view(financial_specialty=dict(_LINKED))

    def test_markers_present_only_when_linked_and_ok(self):
        assert "<!-- dsa-mv:begin -->" in self._linked_render()
        plain = _render_view(fundamental_status="degraded",
                             financial_specialty=dict(_LINKED))
        assert "<!-- dsa-mv:begin -->" not in plain
        unlinked = _render_view(fundamental_status="ok")
        assert "<!-- dsa-mv:begin -->" not in unlinked

    def test_main_drops_financial_detail_full_keeps_them(self):
        from src.deep_research_dims.render import split_movable_business_profile

        main, full = split_movable_business_profile(self._linked_render())
        assert "**72.0/100**" not in main  # 详文健康分（专项承载）从发布主文去除
        assert "**72.0/100**" in full  # 维度子报告事实来源保留
        assert "财务数据" in main  # 核验表两份都在
        assert "行业基率" in main

    def test_business_and_financial_marks_both_split(self):
        """#124 业务标记与 #125 财务标记同 token：两段同时从主文去除。"""
        from src.deep_research_dims.render import split_movable_business_profile

        rendered = _render_view(
            {"status": "generated", "report_id": "fd_202612091200", "created_at": "x"},
            dict(_LINKED),
        )
        main, full = split_movable_business_profile(rendered)
        assert "<!-- dsa-mv:begin -->" not in main
        assert "<!-- dsa-mv:begin -->" not in full
        assert "经营模式" not in main
        assert "**72.0/100**" not in main
        assert "经营模式" in full
        assert "**72.0/100**" in full


# ---------------------------------------------------------------------------
# PDF 链接改写（三模块）
# ---------------------------------------------------------------------------

class TestPdfSpecialtyLinks:
    def _rewrite(self, markdown: str, base_url: str, monkeypatch: pytest.MonkeyPatch) -> str:
        # config 读取分工在入口（_effective_site_base）：resolver base 必传可空
        from src.services.deep_research_service import (
            _effective_site_base,
            _resolve_specialty_pdf_links,
        )

        monkeypatch.setattr(
            type(_cfg()), "report_public_base_url", property(lambda self: base_url)
        )
        return _resolve_specialty_pdf_links(markdown, _effective_site_base())

    def test_three_module_links_rewrite_with_trusted_base(self, monkeypatch: pytest.MonkeyPatch):
        md = (
            "[fa_1 查看正文](/financial-analysis?report=fa_20261209120000_42)\n"
            "[sa_1 查看正文](/sector-analysis?report=sa_202612091200_7)\n"
            "[fd_1 查看正文](/fundamentals?report=fd_202612091200)"
        )
        out = self._rewrite(md, "https://dsa.example.com", monkeypatch)
        assert "https://dsa.example.com/financial-analysis?report=fa_20261209120000_42" in out
        assert "https://dsa.example.com/sector-analysis?report=sa_202612091200_7" in out
        assert "https://dsa.example.com/fundamentals?report=fd_202612091200" in out

    def test_invalid_bases_degrade_and_subpath_base_is_trusted(self, monkeypatch: pytest.MonkeyPatch):
        """无效基地址一律降级为版本文字：URL 用户信息、裸 ?/#、空主机名、
        非法端口；合法部署子路径仍是可信基地址。"""
        md = "[fa_1 查看正文](/financial-analysis?report=fa_20261209120000_42)"
        for bad in ("https://user:password@dsa.example.com",
                    "https://dsa.example.com?",
                    "https://dsa.example.com#home",
                    "http://:443",
                    "https://dsa.example.com:notaport",
                    "https://dsa.example.com\tpath",  # tab（urlparse 吞但原文仍拼出）
                    "https://dsa.example.com\r\n",  # CR/LF
                    "https://dsa.example.com/a\b"):
            out = self._rewrite(md, bad, monkeypatch)
            assert "](/financial-analysis" not in out, bad
            assert "user:password" not in out, bad
        out = self._rewrite(md, "https://dsa.example.com/deploy", monkeypatch)
        assert "https://dsa.example.com/deploy/financial-analysis?report=fa_20261209120000_42" in out

    def test_links_degrade_keeps_single_version_occurrence(self, monkeypatch: pytest.MonkeyPatch):
        """无站点配置 → 版本号精确保留一次（新模板版本号在链接外的 code 内，
        降级只保留「查看正文」；不重复输出同编号两遍）。"""
        md = ("- 📊 **财务专项报告**：`fa_20261209120000_42` "
              "[查看正文](/financial-analysis?report=fa_20261209120000_42)")
        out = self._rewrite(md, "", monkeypatch)
        assert out.count("fa_20261209120000_42") == 1
        assert "查看正文" in out
        assert "](/financial-analysis" not in out

    def test_legacy_link_text_also_degrades_with_code_id(self, monkeypatch: pytest.MonkeyPatch):
        """历史报告链接文字（版本号在链接文字内）降级同样得完整可查版本号。"""
        md = "[fd_202612090900_2556 查看正文](/fundamentals?report=fd_202612090900_2556)"
        out = self._rewrite(md, "", monkeypatch)
        assert "`fd_202612090900_2556` 查看正文" in out

    def test_rendered_html_pipeline_keeps_underscore_printable(self, monkeypatch: pytest.MonkeyPatch):
        """实际 HTML 管线验证（issue #125 复审）：降级版本号经 markdown2 进
        `<code>`，不被强调语法吃掉下划线——pdftotext 可得完整版本号。"""
        import markdown2

        md = "[fa_20261209120000_42 查看正文](/financial-analysis?report=fa_20261209120000_42)"
        html = markdown2.markdown(self._rewrite(md, "", monkeypatch))
        assert "<code>fa_20261209120000_42</code>" in html
        assert "<em>" not in html


class TestPdfEpochInvalidation:
    """PDF 渲染纪元失效（#126 复审）：真实端点 + 真实渲染（weasyprint）。

    覆盖：无配置降级 → 正常配置（三条专项链接 annotation 指向该站）→
    重复同配置不重渲染 → 换址重导（annotation 随新站、旧文件清理）；初版
    PR 的旧裸命名缓存升级；无专项链接的历史 PDF 复用不重导。
    """

    MD_WITH_LINKS = (
        "# 样本报告\n\n"
        "- 📈 基本面专项：`fd_202612091200` [查看正文](/fundamentals?report=fd_202612091200)\n"
        "- 📊 财务专项：`fa_20261209120000_42` [查看正文](/financial-analysis?report=fa_20261209120000_42)\n"
        "- 🏭 板块专项：`sa_202612091200_7` [查看正文](/sector-analysis?report=sa_202612091200_7)\n"
    )

    @pytest.fixture
    def pdf_env(self, monkeypatch, tmp_path):
        """共用架子：真实路由 + 真实渲染（weasyprint 仅包计数）+ 配置/DB/目录缝。"""
        import src.config as config_mod
        from api.v1.endpoints import deep_research as endpoint
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from src.md2pdf import markdown_to_pdf_file as real_render

        state = {"pdf_path": None, "render_calls": 0, "render_args": []}
        real_db = get_db()

        class _FakeDb:
            def __getattr__(self, attr):
                return getattr(real_db, attr)

            def get_deep_research_report(self, rid):
                from types import SimpleNamespace

                if rid != state.get("report_id"):
                    return None
                record = SimpleNamespace(
                    id=rid, md_path=state["md_path"], pdf_path=state["pdf_path"])
                record.to_dict = lambda: {"id": rid, "stock_name": "样本",
                                          "created_at": "2026-12-09T09:00:00"}
                return record

            def set_deep_research_pdf_path(self, rid, pdf_path):
                state["pdf_path"] = pdf_path
                return True

        def _counting_render(markdown_text, output_path):
            state["render_calls"] += 1
            state["render_args"].append((markdown_text, output_path))
            return real_render(markdown_text, output_path)

        monkeypatch.setattr("src.md2pdf.markdown_to_pdf_file", _counting_render)
        monkeypatch.setattr("src.services.deep_research_service.get_db", lambda: _FakeDb())
        monkeypatch.setattr(endpoint, "get_deep_research_dir", lambda: tmp_path)
        app = FastAPI()
        app.include_router(endpoint.router)
        state["client"] = TestClient(app)
        state["monkeypatch"] = monkeypatch
        state["config_type"] = type(config_mod.get_config())
        state["tmp_path"] = tmp_path
        return state

    def _uri_annotations(self, pdf_path: str) -> list:
        from pypdf import PdfReader

        uris = []
        for page in PdfReader(pdf_path).pages:
            for annot in page.get("/Annots") or []:
                action = annot.get_object().get("/A")
                if action is not None and action.get("/URI"):
                    uris.append(str(action["/URI"]))
        return uris

    def _specialty_uris(self, uris: list) -> list:
        return [u for u in uris if "/fundamentals?report=" in u
                or "/financial-analysis?report=" in u or "/sector-analysis?report=" in u]

    def _set_base(self, state, base_url: str) -> None:
        state["monkeypatch"].setattr(
            state["config_type"], "report_public_base_url", property(lambda self: base_url))

    def test_site_base_changes_reexport_and_keep_three_links(self, pdf_env):
        state = pdf_env
        report_id = "600519_202612090900"
        state["report_id"] = report_id
        md_path = state["tmp_path"] / f"{report_id}.md"
        md_path.write_text(self.MD_WITH_LINKS, encoding="utf-8")
        state["md_path"] = str(md_path)
        client = state["client"]

        def _download():
            response = client.get(f"/reports/{report_id}/pdf")
            assert response.status_code == 200, response.text[:200]
            return state["pdf_path"], self._specialty_uris(self._uri_annotations(state["pdf_path"]))

        # 第一次无配置：降级文字形态（版本号保留为可打印文字），无链接 annotation
        self._set_base(state, "")
        first_pdf, first_links = _download()
        assert first_links == [] and first_pdf.endswith(".degraded.pdf")
        renders_after_first = state["render_calls"]

        # 正常配置：重导，三条 annotation 指向该站点；旧降级文件清理（无双写）
        self._set_base(state, "https://dsa.example.com")
        second_pdf, second_links = _download()
        assert len(second_links) == 3, second_links
        assert all(u.startswith("https://dsa.example.com/") for u in second_links)
        assert state["render_calls"] == renders_after_first + 1
        assert (state["tmp_path"] / Path(first_pdf).name).exists()  # 旧降级版本保留（FileResponse 安全）

        # 重复同配置：缓存命中直接返回，零渲染（call count 不变）
        self._set_base(state, "https://dsa.example.com")
        third_pdf, third_links = _download()
        assert third_pdf == second_pdf and third_links == second_links
        assert state["render_calls"] == renders_after_first + 1

        # 回切 A（B→A）：目标文件已完整渲染——复用已有文件不重写（零渲染），
        # 当前指针更新到 A 文件
        self._set_base(state, "")
        degraded_again_pdf, degraded_again_links = _download()
        assert degraded_again_pdf == first_pdf and degraded_again_links == []  # 降级形态原样复用
        assert state["render_calls"] == renders_after_first + 1
        self._set_base(state, "https://dsa.example.com")
        back_pdf, back_links = _download()
        assert back_pdf == second_pdf and back_links == second_links  # 同一文件不重复写
        assert state["render_calls"] == renders_after_first + 1

        # 换址：重导新纪元，三条 annotation 全部指向新站（不漂移、不残留旧站）；
        # 旧版本文件保留（此前响应可能仍持有其 FileResponse 未发送完）
        self._set_base(state, "https://reports2.example.com")
        fourth_pdf, fourth_links = _download()
        assert fourth_pdf != second_pdf
        assert len(fourth_links) == 3
        assert all(u.startswith("https://reports2.example.com/") for u in fourth_links)
        assert not any(u.startswith("https://dsa.example.com/") for u in fourth_links)
        assert (state["tmp_path"] / Path(second_pdf).name).exists()  # 旧版本保留
        # 报告删除收走同一报告全部版本产物（旧命名/纪元/降级精确匹配）；
        # 端到端删除全链由协调者 ASGI 探针覆盖，此处单验收档逻辑
        from src.services.deep_research_service import _remove_pdf_artifacts

        # 渲染中止残留：本报告的真实 mkstemp 临时（含纪元段/降级段/裸命名）
        # 一并收走；其他报告/无关文件不动
        own_temp_epoch = state["tmp_path"] / f"{report_id}.b4453ba2.7f3a91bc.pdf.tmp"
        own_temp_epoch.write_bytes(b"%PDF-1.4 half")
        own_temp_degraded = state["tmp_path"] / f"{report_id}.degraded.7f3a91bc.pdf.tmp"
        own_temp_degraded.write_bytes(b"%PDF-1.4 half")
        own_temp_plain = state["tmp_path"] / f"{report_id}.7f3a91bc.pdf.tmp"
        own_temp_plain.write_bytes(b"%PDF-1.4 half")
        other_temp = state["tmp_path"] / "600519_202612090999.abcdef01.pdf.tmp"
        other_temp.write_bytes(b"%PDF-1.4 other-half")
        unrelated = state["tmp_path"] / "notes.txt"
        unrelated.write_text("无关文件", encoding="utf-8")
        _remove_pdf_artifacts(str(md_path))
        assert not (state["tmp_path"] / Path(second_pdf).name).exists()
        assert not (state["tmp_path"] / Path(fourth_pdf).name).exists()
        assert not (state["tmp_path"] / Path(first_pdf).name).exists()
        assert not own_temp_epoch.exists()  # 本报告纪元临时收走
        assert not own_temp_degraded.exists()  # 本报告降级临时收走
        assert not own_temp_plain.exists()  # 本报告裸临时收走
        assert other_temp.exists()  # 其他报告临时不动
        assert unrelated.exists()  # 无关文件不动
        other_temp.unlink()
        unrelated.unlink()

    def test_legacy_named_pdf_with_specialty_links_upgrades(self, pdf_env):
        """初版 PR 的旧裸命名专项 PDF：按当前有效基地址升级到纪元命名，
        三条 annotation 指向当前站，更新后只保留新版本。"""
        state = pdf_env
        report_id = "600519_202612090700"
        state["report_id"] = report_id
        md_path = state["tmp_path"] / f"{report_id}.md"
        md_path.write_text(self.MD_WITH_LINKS, encoding="utf-8")
        state["md_path"] = str(md_path)
        legacy_pdf = state["tmp_path"] / f"{report_id}.pdf"  # 初版 PR 的裸命名缓存
        legacy_pdf.write_bytes(b"%PDF-1.4 legacy")
        state["pdf_path"] = str(legacy_pdf)
        self._set_base(state, "https://dsa.example.com")
        response = state["client"].get(f"/reports/{report_id}/pdf")
        assert response.status_code == 200, response.text[:200]
        new_pdf = state["pdf_path"]
        assert new_pdf != str(legacy_pdf) and new_pdf.endswith(".pdf") and "degraded" not in new_pdf
        uris = self._uri_annotations(new_pdf)
        assert len(self._specialty_uris(uris)) == 3
        assert all(u.startswith("https://dsa.example.com/") for u in self._specialty_uris(uris))
        assert legacy_pdf.exists()  # 旧裸命名保留（FileResponse 安全），删除时统一收走
        from src.services.deep_research_service import _remove_pdf_artifacts

        _remove_pdf_artifacts(str(md_path))
        assert not legacy_pdf.exists() and not pathlib.Path(new_pdf).exists()  # 删除收走全部版本产物

    def test_truncated_unregistered_epoch_pdf_is_rerendered_not_served(self, pdf_env):
        """renderer 直接写最终路径时进程中止留下的截断非空 epoch 文件
        （DB pdf_path IS NULL）：缓存复用按完整性校验不命中——重渲染完整
        PDF 并原子发布，坏文件不被返回给下载端。"""
        state = pdf_env
        report_id = "600519_202612090600"
        state["report_id"] = report_id
        md_path = state["tmp_path"] / f"{report_id}.md"
        md_path.write_text(self.MD_WITH_LINKS, encoding="utf-8")
        state["md_path"] = str(md_path)
        self._set_base(state, "https://dsa.example.com")
        from src.services.deep_research_service import (
            _effective_site_base,
            _specialty_pdf_epoch,
            _specialty_pdf_target,
        )

        target = _specialty_pdf_target(md_path, _effective_site_base(), True)
        assert f".{_specialty_pdf_epoch(_effective_site_base())}.pdf" in target
        truncated = Path(target)
        truncated.write_bytes(b"%PDF-1.4 truncat")  # 截断非空（无 %%EOF）
        assert state["pdf_path"] is None  # DB 未登记（模拟中止）
        response = state["client"].get(f"/reports/{report_id}/pdf")
        assert response.status_code == 200, response.text[:200]
        new_pdf = state["pdf_path"]
        assert new_pdf == str(truncated)  # 原子发布到同一 epoch 目标
        assert self._specialty_uris(self._uri_annotations(new_pdf))  # 完整产物
        assert b"%%EOF" in Path(new_pdf).read_bytes()[-2048:]

    def test_backfill_failure_keeps_published_file_only_for_deleted_report(self, pdf_env):
        """回填失败语义（#126 复审）：输给并发（未发布）时保留他人正式文件；
        本次发布且报告已删除才收走目标；报告仍在时保留完整可重用文件。"""
        state = pdf_env
        report_id = "600519_202612090500"
        state["report_id"] = report_id
        md_path = state["tmp_path"] / f"{report_id}.md"
        md_path.write_text(self.MD_WITH_LINKS, encoding="utf-8")
        state["md_path"] = str(md_path)
        self._set_base(state, "https://dsa.example.com")
        report_exists = {"yes": True}

        def _fake_set(rid, pdf_path):
            return False  # 回填失败（两种场景同一失败，差异在报告是否仍在）

        import src.services.deep_research_service as svc_mod
        from types import SimpleNamespace

        original_get_db = svc_mod.get_db

        class _SetFailDb:
            def __init__(self, inner):
                self._inner = inner

            def __getattr__(self, attr):
                return getattr(self._inner, attr)

            def get_deep_research_report(self, rid):
                if not report_exists["yes"]:
                    return None  # 场景 2：报告已删除（DB 无此行）
                return self._inner.get_deep_research_report(rid)

            def set_deep_research_pdf_path(self, rid, pdf_path):
                return _fake_set(rid, pdf_path)

        def _patched_get_db():
            return _SetFailDb(original_get_db())

        # —— 场景 1：报告仍在 + 回填失败 → 目标文件保留（完整可重用），返回 None
        report_exists["yes"] = True
        svc_mod.get_db = _patched_get_db
        try:
            from src.services.deep_research_service import (
                _effective_site_base,
                _specialty_pdf_target,
            )

            target = _specialty_pdf_target(md_path, _effective_site_base(), True)
            record = SimpleNamespace(id=report_id, md_path=str(md_path), pdf_path=None)
            result = svc_mod.deep_research_service._generate_pdf(
                record, markdown=self.MD_WITH_LINKS, target=target,
            )
            assert result is None
            assert pathlib.Path(target).exists()  # 完整可重用文件保留
            assert b"%%EOF" in pathlib.Path(target).read_bytes()[-2048:]

            # —— 场景 2：本次发布 + 报告已删除 → 收走目标（无记录孤儿）
            pathlib.Path(target).unlink()
            report_exists["yes"] = False
            result2 = svc_mod.deep_research_service._generate_pdf(
                record, markdown=self.MD_WITH_LINKS, target=target,
            )
            assert result2 is None
            assert not pathlib.Path(target).exists()  # 孤儿已收走
        finally:
            svc_mod.get_db = original_get_db

    def test_delete_race_before_publish_returns_404_without_orphans(
        self, monkeypatch, tmp_path,
    ):
        """发布瞬间 DELETE 抢占（#126 复审）：真实 SQLite/路由/WeasyPrint——
        真实渲染完成、os.link 前真实 DELETE 删掉报告并收走同报告临时，被中断
        的下载返回 404 且无临时/最终 PDF 孤儿；二次下载同为 404。"""
        import asyncio
        import os

        import httpx
        from fastapi import FastAPI
        from threading import Event

        from src.storage import DatabaseManager

        from api.v1.endpoints import deep_research as endpoint
        from src.services import deep_research_service as service

        # 隔离 DB（参照 test_deep_research_lifecycle 形态）：固定格式测试 ID
        # 不落环境默认数据库——临时 SQLite 绑定 tmp_path，断言同库
        monkeypatch.setattr(DatabaseManager, "_instance", None)
        database = DatabaseManager(f"sqlite:///{tmp_path / 'reports.sqlite'}")
        monkeypatch.setattr(service, "get_db", lambda: database)

        root = tmp_path
        monkeypatch.setattr(service, "_DEEP_RESEARCH_DIR", root)
        monkeypatch.setattr(endpoint, "get_deep_research_dir", lambda: root)
        report_id = "600519_202612091415"
        markdown = root / f"{report_id}.md"
        markdown.write_text("# 样本\n\n[详情](/fundamentals?report=fd_202612091200)\n", encoding="utf-8")
        assert database.save_deep_research_report(report_id, "600519", "样本", str(markdown), "success")
        app = FastAPI()
        app.include_router(endpoint.router)
        route = endpoint.router.prefix + "/reports/" + report_id
        publish_reached = Event()
        resume_publish = Event()
        real_link = os.link

        def pause_before_publishing(source, destination, *args, **kwargs):
            if Path(source).name.startswith(report_id + "."):
                assert service._pdf_render_complete(Path(source))
                publish_reached.set()
                assert resume_publish.wait(10)
            return real_link(source, destination, *args, **kwargs)

        async def main():
            transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                with patch.object(os, "link", pause_before_publishing):
                    download = asyncio.create_task(client.get(route + "/pdf"))
                    try:
                        assert await asyncio.to_thread(publish_reached.wait, 10)
                        assert (await client.delete(route)).status_code == 200
                    finally:
                        resume_publish.set()
                    response = await download
                assert response.status_code == 404, response.text
                assert (await client.get(route + "/pdf")).status_code == 404
                assert not list(root.glob(f"{report_id}.*")), list(root.glob(f"{report_id}.*"))

        try:
            asyncio.run(main())
        finally:
            database._engine.dispose()  # 临时 SQLite 收尾（现有 fixture 同款）


    def test_plain_report_without_specialty_links_never_reexports(self, monkeypatch, tmp_path):
        """无专项链接的历史报告：换址后同一完整 PDF 直接返回（无需渲染）；
        正文也缺失时已登记的截断坏文件按 404 口径如实失败（不返回坏文件）。"""
        import src.config as config_mod
        from src.services.deep_research_service import deep_research_service

        report_id = "600519_202612090800"
        md_path = tmp_path / f"{report_id}.md"
        md_path.write_text("# 普通历史报告\n\n正文无专项链接。\n", encoding="utf-8")
        pdf_path = tmp_path / f"{report_id}.pdf"
        # 真实普通缓存形态（完整渲染含 %%EOF 尾标）：统一完整性检查据此复用
        pdf_path.write_bytes(b"%PDF-1.4 fake-old\n%%EOF\n")
        saved = {"pdf_path": str(pdf_path)}
        real = get_db()

        class _FakeDb:
            def __getattr__(self, attr):
                return getattr(real, attr)

            def get_deep_research_report(self, rid):
                from types import SimpleNamespace

                if rid != report_id:
                    return None
                return SimpleNamespace(id=rid, md_path=str(md_path), pdf_path=saved["pdf_path"])

            def set_deep_research_pdf_path(self, rid, p):
                saved["pdf_path"] = p
                return True

        monkeypatch.setattr("src.services.deep_research_service.get_db", lambda: _FakeDb())
        calls = []
        monkeypatch.setattr(
            "src.md2pdf.markdown_to_pdf_file",
            lambda *a, **k: calls.append(1) or (_ for _ in ()).throw(AssertionError("无链接报告不应重导")),
        )
        for base_url in ("", "https://dsa.example.com", "https://other.example.com"):
            monkeypatch.setattr(
                type(config_mod.get_config()), "report_public_base_url",
                property(lambda self, b=base_url: b),
            )
            assert deep_research_service.get_pdf_path(report_id) == str(pdf_path)
        assert calls == []

        # 同一例内：源正文也缺失 + 已登记 PDF 被截断——完整历史原样继续的
        # 分支同样按完整性校验，坏文件按 404 口径如实失败（无源正文无法
        # 重导，不返回坏文件）
        for base_url in ("https://dsa.example.com", ""):
            monkeypatch.setattr(
                type(config_mod.get_config()), "report_public_base_url",
                property(lambda self, b=base_url: b),
            )
            pdf_path.write_bytes(b"%PDF-1.4 truncat")  # 截断（无 %%EOF）
            md_path.unlink(missing_ok=True)  # 无源正文
            assert deep_research_service.get_pdf_path(report_id) is None, base_url
        assert calls == []  # 无源正文：零渲染尝试


def _cfg():
    from src.config import get_config

    return get_config()


# ---------------------------------------------------------------------------
# 财务/板块 ensure 边界
# ---------------------------------------------------------------------------

@pytest.fixture
def financial_env(monkeypatch, tmp_path):
    """隔离财务产物目录并清理同股历史残留。"""
    import src.services.financial_analysis_service as svc

    monkeypatch.setattr(svc, "_REPORT_DIR", tmp_path / "financial_analysis")
    rows, _ = get_db().list_financial_analysis_reports("600519", limit=200, offset=0)
    for r in rows:
        get_db().delete_financial_analysis_report(r["id"])
    yield svc
    rows, _ = get_db().list_financial_analysis_reports("600519", limit=200, offset=0)
    for r in rows:
        get_db().delete_financial_analysis_report(r["id"])


@pytest.fixture
def sector_env(monkeypatch, tmp_path):
    """隔离板块产物目录并清理同股历史残留。"""
    import src.services.sector_analysis_service as svc

    monkeypatch.setattr(svc, "_REPORT_DIR", tmp_path / "sector_analysis")
    rows, _ = get_db().list_sector_analysis_reports("600519", limit=200, offset=0)
    for r in rows:
        get_db().delete_sector_analysis_report(r["id"])
    yield svc
    rows, _ = get_db().list_sector_analysis_reports("600519", limit=200, offset=0)
    for r in rows:
        get_db().delete_sector_analysis_report(r["id"])


def _make_run(timeout_seconds: float):
    from src.core.research_run import ResearchRun

    return ResearchRun(timeout_seconds)


class TestFinancialEnsureBoundaries:
    def test_invalid_code_not_generated(self, financial_env):
        out = financial_env.ensure_specialty_for_deep_research("AAPL", "Apple")
        assert out["status"] == "not_generated"

    def test_remaining_budget_below_reserve_does_not_start(self, financial_env):
        run = _make_run(1.0)  # remaining ≈ 1s < 30s 余量
        out = financial_env.ensure_specialty_for_deep_research("600519", "贵州茅台", run=run)
        assert out["status"] == "not_generated"
        assert "收尾" in out["reason"]

    def test_stopped_run_raises_at_start(self, financial_env):
        from src.core.research_run import ResearchStopped

        run = _make_run(60.0)
        run.stop("cancelled")
        with pytest.raises(ResearchStopped):
            financial_env.ensure_specialty_for_deep_research("600519", "贵州茅台", run=run)

    def test_in_progress_conflict_not_generated(self, financial_env, monkeypatch):
        def _busy(*_args: Any, **_kwargs: Any):
            raise financial_env.FinancialReportInProgressError("该股票的财务报告正在生成")

        monkeypatch.setattr(financial_env, "generate_report", _busy)
        out = financial_env.ensure_specialty_for_deep_research("600519", "贵州茅台")
        assert out["status"] == "not_generated"
        assert "正在独立生成" in out["reason"]

    def test_archived_record_with_missing_body_is_not_linked(self, financial_env, monkeypatch):
        """生成「成功」但查库后正文不可读 → 不给链接（真实文件口径）。"""
        def _fake_generate(*_args: Any, **_kwargs: Any):
            rid = f"fa_{datetime.now():%Y%m%d%H%M%S}"
            md_path = financial_env.get_report_dir() / f"{rid}.md"
            md_path.write_text("", encoding="utf-8")  # 空白正文
            get_db().save_financial_analysis_report({
                "id": rid, "stock_code": "600519", "stock_name": "贵州茅台",
                "md_path": str(md_path), "health_score": 70.0, "analysis_json": "{}",
            })
            return {"report_id": rid, "status": "success"}

        monkeypatch.setattr(financial_env, "generate_report", _fake_generate)
        out = financial_env.ensure_specialty_for_deep_research("600519", "贵州茅台")
        assert out["status"] == "not_generated"
        assert "正文不可读" in out["reason"]


class TestSectorEnsureBoundaries:
    def test_invalid_code_not_generated(self, sector_env):
        out = sector_env.ensure_specialty_for_deep_research("6005191", "样本")
        assert out["status"] == "not_generated"

    def test_remaining_budget_below_reserve_does_not_start(self, sector_env):
        run = _make_run(1.0)
        out = sector_env.ensure_specialty_for_deep_research("600519", "样本", run=run)
        assert out["status"] == "not_generated"
        assert "收尾" in out["reason"]

    def test_timeout_maps_to_not_generated(self, sector_env, monkeypatch):
        monkeypatch.setattr(
            sector_env, "generate_report",
            lambda *a, **k: {"status": "timeout", "report_id": None},
        )
        out = sector_env.ensure_specialty_for_deep_research("600519", "样本")
        assert out["status"] == "not_generated"
        assert "预算超时" in out["reason"]

    def test_input_error_not_generated(self, sector_env, monkeypatch):
        def _bad_input(*_args: Any, **_kwargs: Any):
            raise sector_env.SectorInputError("仅支持 A 股 6 位代码：x")

        monkeypatch.setattr(sector_env, "generate_report", _bad_input)
        out = sector_env.ensure_specialty_for_deep_research("600519", "样本")
        assert out["status"] == "not_generated"
        assert "输入不适用" in out["reason"]

    def test_success_with_missing_record_not_linked(self, sector_env, monkeypatch):
        monkeypatch.setattr(
            sector_env, "generate_report",
            lambda *a, **k: {"status": "success", "report_id": "sa_202612091200_1"},
        )
        out = sector_env.ensure_specialty_for_deep_research("600519", "样本")
        assert out["status"] == "not_generated"
        assert "记录已不可用" in out["reason"]


# ---------------------------------------------------------------------------
# 财务/板块存档 ID：删除后新 ID、仅剩记录不覆盖、候选正文验证
# ---------------------------------------------------------------------------

class _SeqUuid:
    """确定性 uuid4 工厂替身：每次调用依次吐出预设整数（候选序列可控）。"""

    def __init__(self, ints):
        self._ints = list(ints)

    def __call__(self):
        from types import SimpleNamespace

        return SimpleNamespace(int=self._ints.pop(0))


class TestFinancialArchiveIdentity:
    def test_record_left_without_file_is_not_revived(self, financial_env, monkeypatch):
        """仅剩记录的旧 ID（文件已失）不被新归档覆盖重建：首个真实候选与已
        存档 ID 相同时被 guard 确定性跳过，后续候选正常分配。"""
        base = f"fa_{datetime.now():%Y%m%d%H%M%S}"
        rid = f"{base}_42"  # 新分配器真实形态（14 位内随机后缀）
        md_path = financial_env.get_report_dir() / f"{rid}.md"
        md_path.write_text("旧正文", encoding="utf-8")
        get_db().save_financial_analysis_report({
            "id": rid, "stock_code": "600519", "stock_name": "贵州茅台",
            "md_path": str(md_path), "health_score": 70.0, "analysis_json": "{}",
        })
        md_path.unlink()  # 删文件留记录
        monkeypatch.setattr(financial_env, "uuid4", _SeqUuid([42, 43]))
        claimed = financial_env._claim_report_file(base)
        assert claimed is not None
        new_rid, _ = claimed
        assert new_rid == f"{base}_43"  # 首候选被 guard 跳过、次候选分配
        # 旧记录仍在且未被改动；首候选预占文件已清理
        assert get_db().get_financial_analysis_report(rid)["md_path"] == str(md_path)
        assert not (financial_env.get_report_dir() / f"{base}_42.md").exists()

    def test_claim_cleans_reserved_file_when_db_lookup_raises(self, financial_env, monkeypatch):
        """查库抛错：预占空文件清理后原样上抛，不留孤儿。"""
        base = f"fa_{datetime.now():%Y%m%d%H%M%S}"
        monkeypatch.setattr(financial_env, "uuid4", _SeqUuid([7]))

        real = get_db()

        class _BoomDb:
            def __getattr__(self, name):
                return getattr(real, name)

            def get_financial_analysis_report(self, _rid):
                raise RuntimeError("db down")

        monkeypatch.setattr("src.storage.get_db", lambda: _BoomDb())
        with pytest.raises(RuntimeError, match="db down"):
            financial_env._claim_report_file(base)
        assert not (financial_env.get_report_dir() / f"{base}_7.md").exists()

    def test_same_day_candidate_without_body_is_skipped(self, financial_env, monkeypatch):
        """同日 complete 候选正文缺失 → 不复用，走生成（实际正文状态口径）。"""
        rid = "fa_20261209090000"
        get_db().save_financial_analysis_report({
            "id": rid, "stock_code": "600519", "stock_name": "贵州茅台",
            "md_path": str(financial_env.get_report_dir() / "ghost.md"),  # 文件不存在
            "health_score": 70.0,
            "analysis_json": json.dumps({
                "data_contract": _cfg().financial_cache_contract,
                "analysis_version": financial_env._ANALYSIS_VERSION,
                "annual_routing": financial_env._annual_source_expectation("600519"),
                "completeness": "complete",
            }, ensure_ascii=False),
        })
        assert financial_env._same_day_dedup_report("600519") is None
        # 正文可读的候选正常复用（同一记录的 md_path 落上正文）
        ghost_md = financial_env.get_report_dir() / "ghost.md"
        ghost_md.write_text("# 正文\n", encoding="utf-8")
        assert financial_env._same_day_dedup_report("600519") is not None


class TestSectorArchiveIdentity:
    def test_claim_skips_db_occupied_deterministically(self, sector_env, monkeypatch):
        """板块 claim：仅剩记录的候选被确定性跳过（首个真实候选与已存档 ID
        相同），guard 清理预占文件后给后续候选；旧记录不被改动。"""
        base = "sa_202612091200"
        rid = f"{base}11"  # 生产分配器真实形态（无下划线，17 位内随机后缀）
        md_path = sector_env.get_report_dir() / f"{rid}.md"
        md_path.write_text("旧正文", encoding="utf-8")
        get_db().save_sector_analysis_report({
            "id": rid, "stock_code": "600519", "stock_name": "样本",
            "md_path": str(md_path), "sector_score": None, "analysis_json": "{}",
        })
        md_path.unlink()  # 删文件留记录
        monkeypatch.setattr(sector_env, "uuid4", _SeqUuid([11, 12]))
        claimed = sector_env._claim_report_file(base)
        assert claimed is not None
        new_rid, _ = claimed
        assert new_rid == f"{base}12"  # 首候选被 guard 跳过、次候选分配
        assert get_db().get_sector_analysis_report(rid)["md_path"] == str(md_path)
        # 首候选的预占文件已清理
        assert not (sector_env.get_report_dir() / f"{base}11.md").exists()
        # 生产生成 ID 被 dev 既有白名单直接接受（回滚兼容）
        import re

        assert re.fullmatch(r"sa_\d{12}([a-hx]|\d+)?", new_rid)

    def test_claim_cleans_reserved_file_when_db_lookup_raises(self, sector_env, monkeypatch):
        """查库抛错：预占空文件清理后原样上抛，不留孤儿。"""
        base = "sa_202612091200"
        monkeypatch.setattr(sector_env, "uuid4", _SeqUuid([7]))  # 候选 sa_...<7>

        real = get_db()

        class _BoomDb:
            def __getattr__(self, name):
                return getattr(real, name)

            def get_sector_analysis_report(self, _rid):
                raise RuntimeError("db down")

        monkeypatch.setattr("src.storage.get_db", lambda: _BoomDb())
        with pytest.raises(RuntimeError, match="db down"):
            sector_env._claim_report_file(base)
        assert not (sector_env.get_report_dir() / f"{base}7.md").exists()

    def test_new_sector_id_fits_max_length_contract(self, sector_env):
        """随机后缀 ID 满足既有 max_length=32 与端点 pattern（响应可校验）。"""
        claimed = sector_env._claim_report_file(f"sa_{datetime.now():%Y%m%d%H%M}")
        assert claimed is not None
        rid, path = claimed
        assert len(rid) <= 32
        import re

        assert re.fullmatch(r"sa_\d{12}(_\d+|[a-hx]|\d+)?", rid)
        path.unlink(missing_ok=True)


class TestSectorNarrowWindowBudget:
    """板块外层窗口重建（#126 复审）：按实际剩余窗口计算取数/收尾与文案。"""

    def test_expired_outer_budget_returns_timeout_before_any_dispatch(
        self, sector_env, monkeypatch,
    ):
        """外层预算在专项启动前已耗尽：明确超时返回，零派发、不构造零预算。"""
        import time as _time

        from src.patches.eastmoney_patch import request_deadline

        compose_calls: list = []

        def _compose(*args, **kwargs):
            compose_calls.append(1)
            raise AssertionError("外层预算已尽时不应进入生成")

        monkeypatch.setattr(sector_env, "compose_report", _compose)
        token = request_deadline.set(_time.monotonic() - 0.05)
        try:
            result = sector_env.generate_report("600519", "样本")
        finally:
            request_deadline.reset(token)
        assert result["status"] == "timeout"
        assert "外层预算已耗尽" in result["message"]
        assert compose_calls == []

    def test_narrow_window_keeps_real_fetch_chance_and_honest_copy(
        self, sector_env, monkeypatch,
    ):
        """窗口 3 秒：收尾余量缩半，首个派发真实执行；耗尽文案报实际窗口
        （不再谎报配置的 300 秒）。"""
        import time as _time

        from src.patches.eastmoney_patch import request_deadline
        from src.services.sector_analysis_service import BudgetExhausted

        seen: Dict[str, float] = {}
        real_bounded = sector_env.bounded_call

        def _compose(code, name, *, budget):
            seen["total"] = budget.total_seconds
            seen["margin"] = budget.finish_margin
            budget.require_fetch()  # 窄窗口起点未过期：真实派发边界放行
            assert real_bounded(lambda: "fetch-ok", budget=budget) == "fetch-ok"
            raise BudgetExhausted("窄窗口用例：真实 timeout 分支")

        monkeypatch.setattr(sector_env, "compose_report", _compose)
        token = request_deadline.set(_time.monotonic() + 3.0)
        try:
            result = sector_env.generate_report("600519", "样本")
        finally:
            request_deadline.reset(token)
        assert result["status"] == "timeout"
        assert seen["total"] == pytest.approx(3.0, abs=0.6)
        assert seen["margin"] == pytest.approx(1.5, abs=0.6)
        # 文案报实际剩余窗口（{:.0f} 秒），不是配置总预算 300
        assert "总预算（3 秒）已耗尽" in result["message"]


class TestAdoptRejectionReasonPreserved:
    """采纳拒绝时的状态分流（#126 复审）：not_generated 保留原本具体原因，
    不冒充「专项完成但未及采纳」；确有存档/复用结果的晚到才用后者。"""

    def test_cancelled_not_generated_keeps_real_reason(self, financial_env, monkeypatch):
        """ensure 同步停止父并返回 not_generated → 已完成 Future 采纳拒绝：
        存档缺口保留真实停止原因（确定性命中错误状态分支）。"""
        from src.agent.deep_research import orchestrator as orch
        from src.core.research_run import ResearchRun

        svc = financial_env

        class _DoneExecutor:
            def submit(self, fn, *args, **kwargs):
                from concurrent.futures import Future

                fut: Future = Future()
                fut.set_result(fn(*args, **kwargs))
                return fut

        monkeypatch.setattr(orch, "_SPECIALTY_LINK_EXECUTOR", _DoneExecutor())

        def _fake_ensure(code, name, run=None, **kwargs):
            run.stop("cancelled")  # 同步停止父（future 完成时父已取消）
            return {"status": "not_generated", "reason": "研究已停止，财务专项未完成，可在财务分析模块单独生成"}

        # _link_specialty 内经 `from src.services.financial_analysis_service
        # import ensure_specialty_for_deep_research` 局部 import——patch 服务
        # 模块属性即生效。
        monkeypatch.setattr(svc, "ensure_specialty_for_deep_research", _fake_ensure)

        run = ResearchRun(60)
        status = orch._link_specialty("financial", "600519", "贵州茅台", False, run)
        assert status["status"] == "not_generated"
        assert status["reason"] == "研究已停止，财务专项未完成，可在财务分析模块单独生成"
        gap = run.specialty_snapshot("financial")
        assert gap is not None and gap["reason"] == status["reason"], gap


class TestFinancialDispatchBoundary:
    """财务后续供应商阶段的派发边界核对（#123/#126）。"""

    def _patch_generation(self, monkeypatch, svc) -> Dict[str, int]:
        """零出站生成环境：stage-0/年报/季报 stub 合成数据并计数。"""
        import src.config as config_mod
        import src.deep_research_dims.context as context_mod

        monkeypatch.setattr(
            type(config_mod.get_config()), "data_source_profile",
            property(lambda self: "choice"),
        )
        calls = {"stage0": 0, "annual": 0, "quarterly": 0}

        def _fake_stage0(code, ctx, adopted_valuation=None):
            calls["stage0"] += 1
            return {"stock_name": "贵州茅台"}

        monkeypatch.setattr(context_mod, "_safe_fundamental", _fake_stage0)

        def _annual(code):
            calls["annual"] += 1
            return {"years": [], "annual_source": "choice", "annual_routing": "choice"}

        def _quarterly(code, listed_at=None):
            calls["quarterly"] += 1
            return None

        monkeypatch.setattr(svc, "_fetch_annual_series", _annual)
        monkeypatch.setattr(svc, "_fetch_quarterly_current", _quarterly)
        return calls

    def test_cancel_after_stage0_starts_no_further_dispatch(
        self, financial_env, monkeypatch,
    ):
        """stage-0 返回时父轮已取消：年报/季报零派发，ResearchStopped 穿透。"""
        from src.core.research_run import ResearchStopped, parent_cancel_check

        svc = financial_env
        calls = self._patch_generation(monkeypatch, svc)

        def _stopped():
            raise ResearchStopped("父轮已停止")

        token = parent_cancel_check.set(_stopped)
        try:
            with pytest.raises(ResearchStopped):
                svc.generate_report("600519", "贵州茅台")
        finally:
            parent_cancel_check.reset(token)
        assert calls["stage0"] == 1
        assert calls["annual"] == 0 and calls["quarterly"] == 0

    def test_cancel_between_annual_and_quarterly_skips_quarterly(
        self, financial_env, monkeypatch,
    ):
        """年报进行中父轮取消：季报派发前同一边界挡住，零季报出站。"""
        from src.core.research_run import ResearchStopped, parent_cancel_check

        svc = financial_env
        calls = self._patch_generation(monkeypatch, svc)

        def _stopped():
            if calls["annual"] >= 1:  # 年报已派发后的边界核对
                raise ResearchStopped("父轮已停止")

        token = parent_cancel_check.set(_stopped)
        try:
            with pytest.raises(ResearchStopped):
                svc.generate_report("600519", "贵州茅台")
        finally:
            parent_cancel_check.reset(token)
        assert calls["annual"] == 1 and calls["quarterly"] == 0

    def test_ifind_inflight_cancel_falls_back_to_no_choice_dispatch(
        self, financial_env, monkeypatch,
    ):
        """实测反例（#123）：年报 iFinD 进行中父轮取消——供应商失败形态
        （SourceReadError）不得触发 Choice 年报回退派发，ResearchStopped
        穿透（协调者复现脚本回归）。"""
        from data_provider.cross_source_validator import SourceReadError
        from src.core.research_run import ResearchRun, standalone_specialty_scope
        import time as _time

        from src.core.research_run import ResearchStopped

        svc = financial_env
        run = ResearchRun(60)
        attempts: list = []

        def stopped_after_annual(*args, **kwargs):
            attempts.append("in-flight ifind")
            run.stop("cancelled")
            raise SourceReadError("ifind", "transport_failure")

        def choice_fallback(*args, **kwargs):
            attempts.append("after cancellation Choice fallback")
            return {"years": []}

        import src.config as config_mod
        from types import SimpleNamespace

        monkeypatch.setattr(config_mod, "get_config", lambda: SimpleNamespace(
            data_source_profile="choice", fundamental_stage_timeout_seconds=25,
        ))
        monkeypatch.setattr(svc, "_annual_source_expectation", lambda code: "ifind")
        monkeypatch.setattr(
            "data_provider.ifind_http_daily_adapter.ifind_http_annual_series",
            stopped_after_annual,
        )
        monkeypatch.setattr(svc, "_choice_annual_series", choice_fallback)
        with pytest.raises(ResearchStopped):
            with standalone_specialty_scope(run, _time.monotonic() + 20):
                svc._fetch_annual_series("600519")
        assert attempts == ["in-flight ifind"]

    def test_ifind_curl_dispatch_rechecks_cancel_before_spawning(self, financial_env, monkeypatch):
        """curl 共用出站边界（#123）：续期/后续请求派发前核对父取消——取消后
        curl 子进程零启动（period 级重复 guard 已由共同边界承担而移除）。"""
        import subprocess as _sub
        import time as _time
        from types import SimpleNamespace

        import src.config as config_mod
        from src.core.research_run import ResearchRun, ResearchStopped, standalone_specialty_scope

        run = ResearchRun(60)
        spawns: list = []

        real_popen = _sub.Popen

        def tracking_popen(*args, **kwargs):
            spawns.append(1)
            return real_popen(*args, **kwargs)

        monkeypatch.setattr(_sub, "Popen", tracking_popen)
        monkeypatch.setattr(config_mod, "get_config", lambda: SimpleNamespace(
            data_source_profile="choice", fundamental_stage_timeout_seconds=25,
        ))

        run.stop("cancelled")  # 父取消实际发生（gate 核对的 run.check 抛出）

        with pytest.raises(ResearchStopped):
            with standalone_specialty_scope(run, _time.monotonic() + 20):
                from data_provider.ifind_http_daily_adapter import _http_api_curl_post
                _http_api_curl_post("https://fixture.invalid/token", {}, None, label="token refresh")
        assert spawns == []  # curl 子进程零启动

    def test_db_probe_failure_closes_fd_and_removes_reserved_file(
        self, fundamentals_env, monkeypatch
    ):
        """查库抛错：预占文件删除、描述符真实关闭（fstat EBADF），异常原样上抛。"""
        import os as _os

        import src.storage as storage_mod

        svc = fundamentals_env
        real = get_db()

        class _BoomDb:
            def __getattr__(self, attr):
                return getattr(real, attr)

            def get_fundamentals_report(self, _rid):
                raise RuntimeError("db down")

        created_fds: list = []
        real_open = _os.open

        def tracking_open(path, flags, *args):
            fd = real_open(path, flags, *args)
            if flags & _os.O_CREAT:
                created_fds.append(fd)
            return fd

        monkeypatch.setattr(storage_mod, "get_db", lambda: _BoomDb())
        monkeypatch.setattr(_os, "open", tracking_open)
        with pytest.raises(RuntimeError, match="db down"):
            svc._write_fundamentals_archive("600519", "贵州茅台", {"dim": {}}, datetime.now())
        assert created_fds, "应先经 O_CREAT|O_EXCL 原子独占创建预占文件"
        for fd in created_fds:
            with pytest.raises(OSError):
                _os.fstat(fd)  # EBADF：描述符已随失败路径关闭，无泄漏
        assert not list(svc.get_fundamentals_dir().glob("fd_*.md")), "预占文件不留孤儿"

    def test_db_occupied_id_is_skipped_without_overwriting(
        self, fundamentals_env, monkeypatch
    ):
        """已有 DB 同 ID 条目：跳过换新后缀，旧记录与文件不被覆盖、预占已清理。"""
        svc = fundamentals_env
        base = f"fd_{datetime.now():%Y%m%d%H%M}"
        rid = f"{base}_1"
        md_path = svc.get_fundamentals_dir() / f"{rid}.md"
        md_path.write_text("旧正文", encoding="utf-8")
        get_db().save_fundamentals_report({
            "id": rid, "stock_code": "600519", "stock_name": "贵州茅台",
            "md_path": str(md_path),
            "dims_json": "{}", "created_at": datetime.now(),
        })
        md_path.unlink()  # 删文件留记录（分配不重用有记录但缺正文的 ID）

        monkeypatch.setattr(svc, "uuid4", _SeqUuid([1, 2]))  # 候选后缀 1（DB 占）→ 2
        monkeypatch.setattr(svc, "_render_markdown", lambda *a, **k: "# 新正文\n")
        new_rid, _ = svc._write_fundamentals_archive(
            "600519", "贵州茅台", {"dim": {}}, datetime.now()
        )
        assert new_rid == f"{base}_2"  # 首候选被 DB 占用守卫跳过
        row = get_db().get_fundamentals_report(rid)
        assert row is not None and row["md_path"] == str(md_path)  # 旧记录未动
        assert not md_path.exists()  # 旧记录文件仍缺失（未被新存档顶替路径重写）
        assert (svc.get_fundamentals_dir() / f"{base}_2.md").exists()  # 新档真实落盘


class TestFinancialIdFitsContract:
    def test_new_financial_id_fits_max_length_contract(self, financial_env):
        claimed = financial_env._claim_report_file(f"fa_{datetime.now():%Y%m%d%H%M%S}")
        assert claimed is not None
        rid, path = claimed
        assert len(rid) <= 32
        import re

        assert re.fullmatch(r"fa_\d{14}(_\d+)?", rid)
        path.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# run 泛化采纳：三键互不覆盖、晚到不替换
# ---------------------------------------------------------------------------

class TestSpecialtyAdoptionKeys:
    def test_three_keys_adopted_independently(self):
        run = _make_run(60.0)
        assert run.adopt_specialty("fund", {"status": "generated", "report_id": "fd_x"})
        assert run.adopt_specialty("financial", {"status": "generated", "report_id": "fa_x"})
        assert run.adopt_specialty("sector", {"status": "generated", "report_id": "sa_x"})
        assert run.specialty_snapshot("fund")["report_id"] == "fd_x"
        assert run.specialty_snapshot("financial")["report_id"] == "fa_x"
        assert run.specialty_snapshot("sector")["report_id"] == "sa_x"

    def test_late_result_does_not_replace_and_stopped_run_rejects(self):
        run = _make_run(60.0)
        run.adopt_specialty("sector", {"status": "generated", "report_id": "sa_1"})
        run.adopt_specialty("sector", {"status": "generated", "report_id": "sa_2"})
        assert run.specialty_snapshot("sector")["report_id"] == "sa_1"
        run.stop("cancelled")
        assert run.adopt_specialty("sector", {"status": "generated", "report_id": "sa_3"}) is None


# ---------------------------------------------------------------------------
# 同轮估值两项窄复用资格（issue #125，财务专项流程内判定）
# ---------------------------------------------------------------------------

class TestAdoptedValuationReuse:
    def _snapshot(self, observed_at: str | None = None, pe_cal: str = "TTM",
                  pb_cal: str = "MRQ", mv_cal: str = "total_market_cap",
                  source: str = "choice", with_pe: bool = True,
                  with_pb: bool = True, with_mv: bool = True,
                  mv_unqualified: bool = False,
                  growth_field: bool = False) -> Dict[str, Any]:
        from data_provider.cross_source_validator import AnchorReading, adopted_field_record

        when = (datetime.now().date().isoformat() if observed_at is None else observed_at)
        # 快照键与 stage-0 `_safe_fundamental` 产物一致（pe_ttm/pb）；field_meta
        # 按 canonical 字段名（pe_ratio/pb_ratio）索引（_FUNDAMENTAL_FIELDS 映射）。
        snap: Dict[str, Any] = {"field_meta": {}}
        if with_pe:
            snap["pe_ttm"] = 19.09
            snap["field_meta"]["pe_ratio"] = adopted_field_record(
                "pe_ratio", AnchorReading(source, 19.09, caliber=pe_cal, unit="multiple", observed_at=when))
        if with_pb:
            snap["pb"] = 6.19
            snap["field_meta"]["pb_ratio"] = adopted_field_record(
                "pb_ratio", AnchorReading(source, 6.19, caliber=pb_cal, unit="multiple", observed_at=when))
        if with_mv:
            # market_cap 是 stage-0 结果的正规 MV 值键
            snap["market_cap"] = 2.1e12
            if mv_unqualified:
                # 解码成功但输入资格不合格（unit 不符 + stale）——不得省批/采信
                snap["field_meta"]["total_mv"] = adopted_field_record(
                    "total_mv", AnchorReading(source, 123.0, caliber="total_market_cap",
                                              unit="multiple", is_stale=True, observed_at=when))
            else:
                # Money anchor 要求币种标记（Choice _adopt 对 currency_base 同设 CNY）
                snap["field_meta"]["total_mv"] = adopted_field_record(
                    "total_mv", AnchorReading(source, 2.1e12, caliber=mv_cal, unit="currency_base",
                                              currency="CNY", observed_at=when))
        if growth_field:
            # 仅深研来源资格的快照字段（越界反例）：独立财务不得采用
            snap["revenue_growth"] = 12.5
        return snap

    def test_equivalent_same_day_choice_snapshot_yields_valuation_batch_fields(self):
        """资格确认 → 只返回确证合资格的估值批次三项最小 dict（PE/PB/MV，
        不含快照其余部分——其中可能携带仅深研来源资格的数据）；缺 MV（批次
        无法整批省去）不复用。"""
        from src.services.financial_analysis_service import _adopted_valuation_fields

        adopted = _adopted_valuation_fields(self._snapshot(growth_field=True))
        assert adopted is not None
        assert adopted["pe_ttm"] == 19.09 and adopted["pb"] == 6.19
        assert adopted["market_cap"] == 2.1e12
        assert set(adopted["field_meta"]) == {"pe_ratio", "pb_ratio", "total_mv"}
        assert "cross_validation" not in adopted and "errors" not in adopted
        assert "growth" not in adopted  # 快照其余部分不随估值复用越界
        assert _adopted_valuation_fields(self._snapshot(with_mv=False)) is None

    def test_unqualified_mv_reading_does_not_skip_the_batch(self):
        """MV 解码成功但输入资格不合格（unit 不符 + is_stale）→ 不省批、
        不采信（与 PE/PB 同一资格入口，防止越界值经复用进快照/缓存）。"""
        from src.services.financial_analysis_service import _adopted_valuation_fields

        assert _adopted_valuation_fields(self._snapshot(mv_unqualified=True)) is None

    @staticmethod
    def _mv_canonical_variant(quality_status: str, rule_eligible: bool) -> Dict[str, Any]:
        """单看内在条件正常（unit/币种/时间合格）但 canonical 元数据资格
        未确立的 MV 快照（复审反例形态）。"""
        from data_provider.cross_source_validator import AnchorReading, adopted_field_record

        when = datetime.now().date().isoformat()
        snap: Dict[str, Any] = {
            "pe_ttm": 19.09, "pb": 6.19, "market_cap": 2.1e12,
            "field_meta": {
                "pe_ratio": adopted_field_record(
                    "pe_ratio", AnchorReading("choice", 19.09, caliber="TTM", unit="multiple", observed_at=when)),
                "pb_ratio": adopted_field_record(
                    "pb_ratio", AnchorReading("choice", 6.19, caliber="MRQ", unit="multiple", observed_at=when)),
            },
        }
        record = adopted_field_record(
            "total_mv", AnchorReading("choice", 2.1e12, caliber="total_market_cap",
                                      unit="currency_base", currency="CNY", observed_at=when),
        )
        record["quality"] = {"status": quality_status}
        record["rule_eligible"] = rule_eligible
        snap["field_meta"]["total_mv"] = record
        return snap

    def test_mv_canonical_conflict_or_ineligible_does_not_skip_the_batch(self):
        """canonical 元数据 quality=conflict 或 rule_eligible=False 的 MV——
        内在条件单看正常也不省批（跨源矛盾未确立解决不采信）。"""
        from src.services.financial_analysis_service import _adopted_valuation_fields

        assert _adopted_valuation_fields(
            self._mv_canonical_variant("conflict", rule_eligible=True)) is None
        assert _adopted_valuation_fields(
            self._mv_canonical_variant("unverified", rule_eligible=False)) is None
        # 规则标志明确合格的正向 canonical 证据不受影响（合格省批保持）
        assert _adopted_valuation_fields(
            self._mv_canonical_variant("unverified", rule_eligible=True)) is not None

    def test_non_today_observation_not_reusable(self):
        from src.services.financial_analysis_service import _adopted_valuation_fields

        assert _adopted_valuation_fields(self._snapshot(observed_at="2020-01-01")) is None

    def test_unknown_observation_time_not_reusable(self):
        from src.services.financial_analysis_service import _adopted_valuation_fields

        assert _adopted_valuation_fields(self._snapshot(observed_at="")) is None

    def test_non_choice_source_not_reusable(self):
        from src.services.financial_analysis_service import _adopted_valuation_fields

        assert _adopted_valuation_fields(self._snapshot(source="ifind")) is None

    def test_missing_caliber_or_reading_not_reusable(self):
        from src.services.financial_analysis_service import _adopted_valuation_fields

        assert _adopted_valuation_fields(self._snapshot(pe_cal="static")) is None
        assert _adopted_valuation_fields(self._snapshot(with_pe=False)) is None
        assert _adopted_valuation_fields({}) is None

    def test_adopted_fields_readable_by_score_dims_quality_path(self):
        """提取出的两字段 dict 经 ``financial_field_quality``（_score_dims 消费
        路径）可读出 PE/PB 合格读数——复用事实直接承载估值两项。"""
        from src.deep_research_dims.fundamental_dim import eligible_financial_value
        from src.services.financial_analysis_service import _adopted_valuation_fields

        adopted = _adopted_valuation_fields(self._snapshot())
        assert adopted is not None
        assert eligible_financial_value(adopted, "pe_ratio") == 19.09
        assert eligible_financial_value(adopted, "pb_ratio") == 6.19
        # MV 无 _FUNDAMENTAL_FIELDS 映射：经正规键 market_cap + canonical 元
        # 数据（field_meta.total_mv）可读（与 _safe_fundamental 合并写回同键）
        assert adopted["market_cap"] == 2.1e12
        assert adopted["field_meta"]["total_mv"]["value"] == 2.1e12


# ---------------------------------------------------------------------------
# 同轮估值复用的真实出站边界（issue #125 复审）：_safe_fundamental 全链真实
# 执行，只有 DataFetcherManager 聚合出站单点计数（请求边界）。
# ---------------------------------------------------------------------------

class TestSameDayCandidateObservationGate:
    """同日候选与本轮已知估值事实的可比验证（#126 复审）。

    深研联动（本轮快照观测日已确证为今天）：候选观测点冲突或缺少对应已知
    证据时跳过、继续检查其他合格候选——不让旧观测冒充本轮证据进关联；
    独立入口（无父事实）不核观测，原条件不变。锁成功与已有生成在途两分支
    同一校验。
    """

    def _evidence(self, snapshot: Optional[Dict[str, Any]] = None) -> Dict[str, str]:
        from src.services.financial_analysis_service import _known_observation_evidence

        evidence = _known_observation_evidence(snapshot or TestAdoptedValuationReuse()._snapshot())
        assert evidence is not None
        return evidence

    def _seed(self, svc, observed_at: Any, suffix: str) -> str:
        """真实可读的同日 complete 候选（观测证据按参数构造）。"""
        from src.config import get_config

        rid = f"fa_20261209090000_{suffix}"
        svc._REPORT_DIR.mkdir(parents=True, exist_ok=True)
        md_path = svc._REPORT_DIR / f"{rid}.md"
        md_path.write_text("# 候选正文\n", encoding="utf-8")
        valuation = {"pe_ttm": 19.09, "pb": 6.19}
        if observed_at is not None:
            valuation["observed_at"] = observed_at
            valuation["pb_observed_at"] = observed_at
        get_db().save_financial_analysis_report({
            "id": rid, "stock_code": "600519", "stock_name": "贵州茅台",
            "md_path": str(md_path), "health_score": 70.0,
            "analysis_json": json.dumps({
                "data_contract": get_config().financial_cache_contract,
                "analysis_version": svc._ANALYSIS_VERSION,
                "annual_routing": svc._annual_source_expectation("600519"),
                "completeness": "complete",
                "valuation": valuation,
            }, ensure_ascii=False),
        })
        return rid

    def test_conflicting_observation_is_skipped(self, financial_env):
        """候选观测日为旧观测（真实反例形态）+ 本轮已知今天 → 跳过该候选；
        独立入口（无父事实）原条件照常复用。"""
        svc = financial_env
        rid = self._seed(svc, "2026-11-27", "conflict")
        assert svc._same_day_dedup_report("600519", self._evidence()) is None
        assert svc._same_day_dedup_report("600519", None) is not None
        get_db().delete_financial_analysis_report(rid)

    def test_same_day_observation_hit_is_reused(self, financial_env):
        """同口径同观测候选（实际观测日=今天）：合法日缓存重放原报告。"""
        svc = financial_env
        today = datetime.now().date().isoformat()
        rid = self._seed(svc, today, "sameday")
        existing = svc._same_day_dedup_report("600519", self._evidence())
        assert existing is not None and existing["id"] == rid
        assert existing["markdown"] == "# 候选正文\n"  # 同一次读取随候选带回

    def test_prior_trading_day_observation_gates_by_actual_day(self, financial_env):
        """本轮观测日为合法 T-1（开盘前/非交易日最近完成交易日）：存档核对按
        实际观测日进行——候选同日命中、今天候选反成冲突跳过；省取资格不受影
        响（T-1 快照的 ``_adopted_valuation_fields`` 仍为 None，不扩为省取）。"""
        from src.services.financial_analysis_service import (
            _adopted_valuation_fields,
            _known_observation_evidence,
        )

        svc = financial_env
        from datetime import timedelta as _td

        prior_day = (datetime.now().date() - _td(days=1)).isoformat()
        snap = TestAdoptedValuationReuse()._snapshot(observed_at=prior_day)
        evidence = _known_observation_evidence(snap)
        assert evidence is not None  # 合格实际非未来观测参与存档核对
        assert set(evidence) == {"observed_at", "pb_observed_at"}
        assert _adopted_valuation_fields(snap) is None  # 省取资格不变（窄口径）

        rid_prior = self._seed(svc, prior_day, "t1prior")
        existing = svc._same_day_dedup_report("600519", evidence)
        assert existing is not None and existing["id"] == rid_prior
        get_db().delete_financial_analysis_report(rid_prior)

        rid_today = self._seed(svc, datetime.now().date().isoformat(), "t1today")
        assert svc._same_day_dedup_report("600519", evidence) is None  # 观测点冲突
        get_db().delete_financial_analysis_report(rid_today)

    def test_missing_evidence_candidate_is_skipped_then_next_hit(self, financial_env):
        """候选缺少对应已知证据（无观测日）→ 跳过并继续检查下一个合格候选；
        无父事实时不跳过。"""
        svc = financial_env
        ghost = self._seed(svc, None, "noevidence")
        today = datetime.now().date().isoformat()
        rid = self._seed(svc, today, "evidence")
        existing = svc._same_day_dedup_report("600519", self._evidence())
        assert existing is not None and existing["id"] == rid  # 跳过缺证据、命中合格候选
        assert svc._same_day_dedup_report("600519", None) is not None  # 独立入口不受影响
        for r in (ghost, rid):
            get_db().delete_financial_analysis_report(r)

    def test_in_flight_branch_applies_the_same_gate(self, financial_env):
        """已有生成在途分支同一校验：不合格候选跳过后按在途错误处理，合格
        候选照常 already_exists。"""
        svc = financial_env
        self._seed(svc, "2026-11-27", "inflight")
        assert svc._try_acquire_dedup_lock("600519") is True
        try:
            with pytest.raises(svc.FinancialReportInProgressError):
                svc.generate_report("600519", "贵州茅台", adopted_valuation=TestAdoptedValuationReuse()._snapshot())
        finally:
            svc._release_dedup_lock("600519")

    def test_qualified_ifind_observation_gates_stale_candidate(self, financial_env):
        """iFinD-primary 合格 PE/PB 已知观测同样参与存档核对（#126 复审）：
        昨日存档不再冒充同日复用（观测点冲突跳过、同观测候选照常命中）；
        省取资格仍沿同一 Choice 来源身份窄口径，不随观测核对放宽。"""
        svc = financial_env
        from datetime import timedelta as _td

        from src.services.financial_analysis_service import _adopted_valuation_fields

        snap = TestAdoptedValuationReuse()._snapshot(source="ifind")
        evidence = svc._known_observation_evidence(snap)
        assert evidence is not None
        assert set(evidence) == {"observed_at", "pb_observed_at"}
        assert _adopted_valuation_fields(snap) is None  # 省批资格不变（Choice-only）

        yesterday = (datetime.now().date() - _td(days=1)).isoformat()
        rid_stale = self._seed(svc, yesterday, "ifindstale")
        assert svc._same_day_dedup_report("600519", evidence) is None  # 观测点冲突
        rid_today = self._seed(svc, datetime.now().date().isoformat(), "ifindsameday")
        existing = svc._same_day_dedup_report("600519", evidence)
        assert existing is not None and existing["id"] == rid_today
        for r in (rid_stale, rid_today):
            get_db().delete_financial_analysis_report(r)


class TestRealFundamentalOutboundBoundary:
    def _raw_context(self, observed_at: str | None = None, growth_gone: bool = False,
                     mv_unqualified: bool = False) -> Dict[str, Any]:
        """manager.get_fundamental_context 的真实聚合形态（Choice 主源）。"""
        from data_provider.cross_source_validator import AnchorReading, adopted_field_record

        when = (datetime.now().date().isoformat() if observed_at is None else observed_at)
        valuation_meta = {
            "pe_ratio": adopted_field_record("pe_ratio", AnchorReading("choice", 19.09, caliber="TTM", unit="multiple", observed_at=when)),
            "pb_ratio": adopted_field_record("pb_ratio", AnchorReading("choice", 6.19, caliber="MRQ", unit="multiple", observed_at=when)),
        }
        if mv_unqualified:
            # 复审真实反例：native 值 999，但其采纳记录解码自不合格读数
            # （unit=multiple + is_stale → rule_eligible=False）
            valuation_meta["total_mv"] = adopted_field_record(
                "total_mv", AnchorReading("choice", 123.0, caliber="total_market_cap",
                                          unit="multiple", is_stale=True, observed_at=when))
        else:
            valuation_meta["total_mv"] = adopted_field_record(
                "total_mv", AnchorReading("choice", 999.0, caliber="total_market_cap",
                                          unit="currency_base", currency="CNY", observed_at=when))
        growth_data = {} if growth_gone else {
            "revenue": 1.5e10, "net_profit": 8.6e10, "roe": 30.5,
            "gross_margin": 91.2, "revenue_growth": 12.5, "net_profit_yoy": -1.9,
        }
        return {
            "stock_name": "贵州茅台", "source": "choice", "errors": [],
            "valuation": {"status": "ok", "errors": [],
                          "data": {"pe_ratio": 19.09, "pb_ratio": 6.19, "total_mv": 999.0},
                          "field_meta": valuation_meta},
            "growth": {"status": "ok", "errors": [], "data": growth_data,
                       "field_meta": {} if growth_gone else {
                           "revenue_growth": adopted_field_record("revenue_growth", AnchorReading("choice", 12.5, observed_at=when)),
                       }},
            "boards": {"status": "failed", "errors": [], "data": {}, "field_meta": {}},
            "research": {}, "cross_validation": None,
        }

    def _run_generate(self, monkeypatch, tmp_path, adopted_valuation, observed_counts,
                      raw_override: Dict[str, Any] | None = None,
                      saved_snapshots: list | None = None):
        """真实 generate_report（choice 分支全链）：聚合出站单点计数。"""
        import src.config as config_mod
        from data_provider.cross_source_validator import AnchorReading, adopted_field_record
        from src.agent.tools import data_tools
        from src.deep_research_dims import context as context_mod
        from src.deep_research_dims import dim_cache
        from src.services import financial_analysis_service as svc

        monkeypatch.setattr(svc, "_REPORT_DIR", tmp_path / "financial_analysis")
        monkeypatch.setattr(svc, "_fetch_annual_series", lambda code, limit=4: {
            "years": [
                {"year": 2025, "revenue": 150.0, "net_profit": 86.0, "gross_margin": 91.5,
                 "roe": 30.0, "debt_ratio": 25.0, "op_cash_flow": 92.0,
                 "assets_total": 300.0, "total_debt": 120.0, "period": "2025-12-31"},
                {"year": 2024, "revenue": 140.0, "net_profit": 80.0, "gross_margin": 91.0,
                 "roe": 29.0, "debt_ratio": 26.0, "op_cash_flow": 85.0,
                 "assets_total": 280.0, "total_debt": 110.0, "period": "2024-12-31"},
            ], "status": "ok", "listed_at": "2001-08-27",
        })
        monkeypatch.setattr(svc, "_fetch_quarterly_current", lambda code, **kwargs: None)
        monkeypatch.setattr(config_mod.get_config(), "data_source_profile", "choice", raising=False)
        # 快照缓存不在被测范围：强制真实聚合路径（_safe_fundamental 经函数内
        # import 从 dim_cache 取这两个名字）；save_snapshot 捕获以核对缓存不
        # 被越界值污染
        from src.deep_research_dims import dim_cache

        monkeypatch.setattr(dim_cache, "load_snapshot", lambda *a, **k: None)

        def _capture_save(key, payload):
            if saved_snapshots is not None:
                saved_snapshots.append(dict(payload or {}))

        monkeypatch.setattr(dim_cache, "save_snapshot", _capture_save)

        real_ctx = context_mod.SharedContext("600519", "贵州茅台", datetime.now().isoformat())

        def _counting_manager():
            class _Manager:
                def get_fundamental_context(self, code, budget_seconds=60.0, include_sector_flows=True,
                                            valuation_omit=()):
                    observed_counts.setdefault("omits", []).append(valuation_omit)
                    observed_counts["aggregations"] += 1
                    return self._raw

            manager = _Manager()
            manager._raw = raw_override if raw_override is not None else self._raw_context()
            return manager

        monkeypatch.setattr(data_tools, "_get_fetcher_manager", _counting_manager)
        # build_shared_context（非 choice 分支不达）；choice 分支用真实 SharedContext
        monkeypatch.setattr(context_mod, "build_shared_context", lambda c, n: real_ctx)
        return svc.generate_report("600519", "贵州茅台", adopted_valuation=adopted_valuation)

    def test_equivalent_same_run_snapshot_skips_aggregation_outbound(self, financial_env, monkeypatch, tmp_path):
        """等价同轮快照 → 聚合出站 0（合格省一处真实重复），估值来自快照。"""
        from src.services.financial_analysis_service import _adopted_valuation_fields
        from tests.test_issue125_specialty_link import TestAdoptedValuationReuse

        observed = {"aggregations": 0}
        snapshot = TestAdoptedValuationReuse()._snapshot()  # _safe_fundamental result 形态
        assert _adopted_valuation_fields(snapshot) is not None
        out = self._run_generate(monkeypatch, tmp_path, snapshot, observed)
        # 其余数据照常独立聚合（1 次）；省去的是 Choice 估值批次出站
        # （omit 三指标真实传到 manager 请求边界，ChoiceAdapter 据此跳过
        # PETTM/PB/MV 同批 CSS 查询——合格省一处真实重复）
        assert observed["aggregations"] == 1
        assert observed.get("omits") == [("PETTM", "PB", "MV")]
        valuation = out["analysis"]["valuation"]
        assert valuation["pe_ttm"] == 19.09 and valuation["pb"] == 6.19
        # 快照其余部分（cross_validation/增长 field_meta）不进独立报告
        # （choice 聚合的快照块不含仅深研来源资格的数据）
        assert out["analysis"].get("financial_snapshot") in (None, {})

    def test_none_or_unequal_candidate_actually_requests_aggregation(self, financial_env, monkeypatch, tmp_path):
        """无候选/不等价候选 → 聚合实际请求 1 次；独立口径下其他数据与验证正常。"""
        observed = {"aggregations": 0}
        out = self._run_generate(monkeypatch, tmp_path, None, observed)
        assert observed["aggregations"] == 1  # 不等价仍实际请求
        assert observed.get("omits") == [()]  # 无确证快照：估值批次照查
        valuation = out["analysis"]["valuation"]
        assert valuation["pe_ttm"] == 19.09  # 估值来自真实聚合口径
        # 正常独立口径的其他数据（增长块评分）保留
        assert out["analysis"]["dims"]["growth"]["score"] is not None

    def test_unequal_observation_day_requests_aggregation(self, financial_env, monkeypatch, tmp_path):
        """快照观测日非今天 → 不复用，聚合实际请求。"""
        observed = {"aggregations": 0}
        stale = self._raw_context(observed_at="2020-01-01")
        out = self._run_generate(monkeypatch, tmp_path, stale, observed)
        assert observed["aggregations"] == 1
        assert observed.get("omits") == [()]  # 观测日不等价：批次照查
        assert out["report_id"]

    def test_unqualified_mv_does_not_skip_batch_or_pollute_snapshot(self, financial_env, monkeypatch, tmp_path):
        """复审真实反例：候选快照的 MV 记录解码自不合格读数（123/unit
        multiple/is_stale，native 真实值 999）→ 整批照查（omits 空），聚合
        结果与 24h 快照缓存取 native 值 999，123 不经复用越界写入。"""
        from tests.test_issue125_specialty_link import TestAdoptedValuationReuse

        observed: Dict[str, Any] = {"aggregations": 0, "omits": []}
        saved: list = []
        raw = self._raw_context(mv_unqualified=True)
        candidate = TestAdoptedValuationReuse()._snapshot()
        # 候选里是被污染过的 123（record 元数据与标量自洽但资格不合格）
        candidate["market_cap"] = 123.0
        out = self._run_generate(monkeypatch, tmp_path, candidate, observed,
                                 raw_override=raw, saved_snapshots=saved)
        assert observed["omits"] == [()]  # 无资格 MV：原估值批次照查
        valuation = out["analysis"]["valuation"]
        assert valuation["pe_ttm"] == 19.09 and valuation["pb"] == 6.19
        # 聚合 native 值 999 生效，候选 123 不经复用污染正规键/缓存
        assert out["analysis"].get("snapshot_market_cap") in (None, 999.0)
        assert saved, "聚合完成应写 24h 快照缓存"
        for saved_payload in saved:
            assert saved_payload.get("market_cap") == 999.0


# ---------------------------------------------------------------------------
# Choice 估值批次的省批边界（issue #125 复审）：真 spawn + 真 pipe 的 fake SDK，
# 按 CSS 请求行计数（仓库既有合格来源覆盖与查询计数形态）。
# ---------------------------------------------------------------------------

from tests.test_issue50_choice_budget import fake_sdk_process, _calls  # noqa: F401,E402


class TestChoiceValuationBatchOmit:
    def test_full_batch_omit_skips_valuation_css(self, fake_sdk_process, monkeypatch):
        """三项确证 omit（PETTM/PB/MV）→ snapshot 省估值批次：估值指标与
        交易日历（completed_day/trading_dates 同批）都不出站。"""
        from data_provider.choice_adapter import ChoiceAdapter

        ChoiceAdapter().snapshot(
            "600519", deadline=monotonic() + 30,
            omit_indicators=("PETTM", "PB", "MV"), include_optional=False,
        )
        joined = "\n".join(_calls(fake_sdk_process))
        for indicator in ("PETTM", "PB", "MV"):
            assert indicator not in joined  # 估值批次整块省去（含交易日历批）

    def test_partial_omit_still_queries_whole_batch(self, fake_sdk_process):
        """部分确证（仅 PE/PB，缺 MV）→ 批次照查（三指标同批 CSS，不为部分
        复用拆批）。"""
        from data_provider.choice_adapter import ChoiceAdapter

        ChoiceAdapter().snapshot(
            "600519", deadline=monotonic() + 30,
            omit_indicators=("PETTM", "PB"), include_optional=False,
        )
        joined = "\n".join(_calls(fake_sdk_process))
        assert "PETTM" in joined and "PB" in joined and "MV" in joined

    def test_without_omit_batch_queries_normally(self, fake_sdk_process):
        """无确证快照（默认）→ 估值批次照查，MV 返回合格数值。"""
        from data_provider.choice_adapter import ChoiceAdapter

        out = ChoiceAdapter().snapshot(
            "600519", deadline=monotonic() + 30, include_optional=False,
        )
        joined = "\n".join(_calls(fake_sdk_process))
        assert "PETTM" in joined
        assert out["valuation"].get("pe_ratio") == 10.0
        assert out["valuation"].get("pb_ratio") == 2.0


# ---------------------------------------------------------------------------
# 窄截止竞态：future 已完成但越过专项绝对截止 → 采纳口复核不采纳
# （issue #125 定点复审；不改共有 wait_for 的其他调用方语义）
# ---------------------------------------------------------------------------

class TestAdoptionDeadlineRecheck:
    def test_completed_future_past_specialty_deadline_is_not_adopted(self, monkeypatch):
        """确定性反例：future 已完成但复核时刻已越过专项窗口（run 剩余进收尾
        余量）——返回「预算超时」gap、不进 run 采纳；共有 wait_for 的其他
        调用方语义不变（本测试仅替换本实例的等待实现以确定性复现竞态）。"""
        import time as _time

        import src.agent.deep_research.orchestrator as orch
        import src.services.sector_analysis_service as sector_svc
        from src.core.research_run import ResearchRun

        run = ResearchRun(30.4)  # window = remaining - 30 = 0.4s

        class _DoneExecutor:
            def submit(self, fn, *args, **kwargs):
                from concurrent.futures import Future

                fut: Future = Future()
                fut.set_result(fn(*args, **kwargs))
                return fut

        monkeypatch.setattr(orch, "_SPECIALTY_LINK_EXECUTOR", _DoneExecutor())

        def _fake_ensure(code, name, run=None, **kwargs):
            # 板块自身期限先耗尽（收尾余量内）：复核时刻 remaining ≤ reserve
            run.deadline = _time.monotonic() + 29.5
            return {"status": "generated", "report_id": "sa_202612090900"}

        monkeypatch.setattr(sector_svc, "ensure_specialty_for_deep_research", _fake_ensure)
        status = orch._link_specialty("sector", "600519", "样本", False, run)
        assert status["status"] == "not_generated"
        assert "预算超时" in status["reason"]
        # ensure 的 generated 结果未进 run 采纳（快照是超时 gap）
        snapshot = run.specialty_snapshot("sector")
        assert snapshot["status"] == "not_generated"
        assert not snapshot.get("report_id")


# ---------------------------------------------------------------------------
# 板块 ensure 的自身期限复核（issue #125 定点复审）：真 _link_specialty →
# 真板块 ensure，仅 stub storage/generator；DB/正文尾段超过板块自身截止
# （仍早于父截止）时晚到链接不进本轮。
# ---------------------------------------------------------------------------

class TestSectorOwnDeadlineRecheck:
    def test_tail_over_own_deadline_is_not_linked_even_within_parent_window(
        self, sector_env, monkeypatch, tmp_path,
    ):
        """父 90s、板块自身 0.05s：生成 0.03s 完成、查库+正文尾段 0.08s——
        越过板块自身截止（未越父窗口）→ 本轮不关联（「预算超时」缺口），
        存档按独立档案规则保留在模块历史。"""
        import time as _time

        import src.config as config_mod
        from src.agent.deep_research import orchestrator as orch
        from src.services import sector_analysis_service as svc

        monkeypatch.setattr(type(config_mod.get_config()), "sector_analysis_report_timeout_seconds",
                            property(lambda self: 0.05))
        monkeypatch.setattr(svc, "_REPORT_DIR", tmp_path / "sector_analysis")

        saved: Dict[str, Dict[str, Any]] = {}

        real_db = get_db()

        class _FakeDb:
            def __getattr__(self, name):
                return getattr(real_db, name)  # 其余方法委托真实 DB（fixture 清理不受影响）

            def save_sector_analysis_report(self, record, deadline=None):
                saved[record["id"]] = dict(record)
                return True

            def get_sector_analysis_report(self, rid):
                return saved.get(rid)

        monkeypatch.setattr("src.storage.get_db", lambda: _FakeDb())

        def _stub_generate(code, name, **kwargs):
            # 真实生成在板块自身边界内完成并存档（stub 只省上游出站）
            _time.sleep(0.03)
            rid = f"sa_20261209090001_{int(_time.monotonic() * 1e6) % 10**16}"
            md_path = svc.get_report_dir() / f"{rid}.md"
            md_path.write_text("# 板块正文\n", encoding="utf-8")
            saved[rid] = {"id": rid, "stock_code": code, "stock_name": name,
                          "md_path": str(md_path), "sector_score": None,
                          "analysis_json": "{}"}
            return {"status": "success", "report_id": rid}

        monkeypatch.setattr(svc, "generate_report", _stub_generate)
        real_read = svc.read_report_body

        def _slow_read(record):
            _time.sleep(0.08)  # DB/正文尾段超过板块自身截止
            return real_read(record)

        monkeypatch.setattr(svc, "read_report_body", _slow_read)

        from src.core.research_run import ResearchRun

        run = ResearchRun(90.0)  # 父 90s：closing reserve 后父窗口远未耗尽
        status = orch._link_specialty("sector", "600519", "样本", False, run)
        assert status["status"] == "not_generated"
        assert "板块专项预算超时" in status["reason"]
        # 本轮未采纳；晚到存档保留在独立入口历史
        assert run.specialty_snapshot("sector")["status"] == "not_generated"
        assert len(saved) == 1  # 存档保留（独立档案规则）
        detail = _FakeDb().get_sector_analysis_report(next(iter(saved)))
        assert detail is not None and detail["md_path"]


# ---------------------------------------------------------------------------
# 深研联动专项的在途子任务完成跟踪（issue #126 复审）
# ---------------------------------------------------------------------------

class TestLinkedSpecialtyCleanupTracking:
    """放弃等待仍在途的专项子任务经 lifecycle-only 回调登记父 run。

    确定性回归（真实 bounded sector worker 由 Event 持有）：专项取数窗口先
    到期、外层 ensure 已返回且父 run 已终结（报告可终结/发布）时，父 clean/
    同键去重仍被在途 worker 持有，worker 真实退出后才释放——SSE cleaned/done
    不早于真实收尾，也不在 specialty 内同步等待（partial_ready 不受影响）。
    """

    def test_abandoned_bounded_worker_holds_parent_clean_until_exit(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event
        from time import monotonic

        from src.core.research_run import (
            ResearchRun,
            parent_cancel_check,
            standalone_specialty_scope,
        )
        from src.services.sector_analysis_service import (
            BudgetExhausted,
            ReportBudget,
            bounded_call,
        )

        started, release, exited, cleaned = [Event() for _ in range(4)]
        run = ResearchRun(60)

        def native_fetch() -> None:
            started.set()
            try:
                assert release.wait(3)
            finally:
                exited.set()

        def linked_ensure() -> str:
            with standalone_specialty_scope(run, monotonic() + 5):
                try:
                    bounded_call(
                        native_fetch,
                        budget=ReportBudget(0.5, cancel_check=parent_cancel_check.get()),
                    )
                except BudgetExhausted:
                    return "not_generated"
            raise AssertionError("Expected the fetch window to expire before native work exits")

        try:
            with ThreadPoolExecutor(max_workers=1) as executor:
                outer = executor.submit(linked_ensure)
                run.track(outer)
                run.when_clean(cleaned.set)
                assert started.wait(2)
                assert outer.result(timeout=2) == "not_generated"
                run.finish()  # 主报告终结/发布路径不等 clean
                assert run.finalized
                assert not run.clean  # 同键去重仍被在途 worker 持有（修复前此处已释放）
                assert not cleaned.wait(0.2)
                assert not exited.is_set()  # 未同步等待专项：worker 仍真实在途
        finally:
            release.set()
            assert exited.wait(2)

        assert cleaned.wait(2), "Run did not clean after in-flight specialty fetch exited"

    def test_completion_tracker_contexts_and_release(self):
        """completion_tracker 三态：独立调用 None、主流程 run.track、专项独立
        身份内经注入回调；scope 退出复原不泄漏，登记的 future 完成即释放。"""
        from concurrent.futures import Future
        from time import monotonic

        from src.core.research_run import (
            ResearchRun,
            completion_tracker,
            standalone_specialty_scope,
        )

        assert completion_tracker() is None  # 独立普通调用：行为不变
        run = ResearchRun(60)
        with run.bind():
            assert completion_tracker() == run.track  # 深研主流程
        with standalone_specialty_scope(run, monotonic() + 5):
            assert completion_tracker() == run.track  # 专项内经 lifecycle-only 回调
        assert completion_tracker() is None  # scope 退出复原
        future: Future[None] = Future()
        with standalone_specialty_scope(run, monotonic() + 5):
            tracker = completion_tracker()
        assert tracker is not None
        tracker(future)  # 嵌套放弃场景：登记后 clean 翻转 False
        assert not run.clean
        future.set_result(None)
        assert run.clean
