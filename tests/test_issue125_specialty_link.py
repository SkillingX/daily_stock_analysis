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
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from tests.test_issue124_specialty_link import _payload, get_db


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
        from src.services.deep_research_service import _resolve_specialty_pdf_links

        monkeypatch.setattr(
            type(_cfg()), "report_public_base_url", property(lambda self: base_url)
        )
        return _resolve_specialty_pdf_links(markdown)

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

    def test_links_degrade_to_code_version_text_without_config(self, monkeypatch: pytest.MonkeyPatch):
        """无站点配置 → 版本号代码样式文字（markdown2 不吃下划线，可打印查找）。"""
        md = "[fa_1 查看正文](/financial-analysis?report=fa_20261209120000_42)"
        out = self._rewrite(md, "", monkeypatch)
        assert "`fa_20261209120000_42` 查看正文" in out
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

        md = "[fa_1 查看正文](/financial-analysis?report=fa_20261209120000_42)"
        html = markdown2.markdown(self._rewrite(md, "", monkeypatch))
        assert "<code>fa_20261209120000_42</code>" in html
        assert "<em>" not in html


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

class TestFinancialArchiveIdentity:
    def test_record_left_without_file_is_not_revived(self, financial_env, monkeypatch):
        """仅剩记录的旧 ID（文件已失）不被新归档覆盖重建。"""
        rid = "fa_20261209120000"
        md_path = financial_env.get_report_dir() / f"{rid}.md"
        md_path.write_text("旧正文", encoding="utf-8")
        get_db().save_financial_analysis_report({
            "id": rid, "stock_code": "600519", "stock_name": "贵州茅台",
            "md_path": str(md_path), "health_score": 70.0, "analysis_json": "{}",
        })
        md_path.unlink()  # 删文件留记录
        claimed = financial_env._claim_report_file(f"fa_{datetime.now():%Y%m%d%H%M%S}")
        assert claimed is not None
        new_rid, _ = claimed
        assert new_rid != rid
        # 旧记录仍在且未被改动
        assert get_db().get_financial_analysis_report(rid)["md_path"] == str(md_path)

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
    def test_claim_skips_db_occupied_and_regenerate_after_delete_uses_new_id(self, sector_env):
        """板块 claim：仅剩记录的旧 ID 跳过；删除后同分钟再生成拿新 ID。"""
        rid = "sa_202612091200"
        md_path = sector_env.get_report_dir() / f"{rid}.md"
        md_path.write_text("旧正文", encoding="utf-8")
        get_db().save_sector_analysis_report({
            "id": rid, "stock_code": "600519", "stock_name": "样本",
            "md_path": str(md_path), "sector_score": None, "analysis_json": "{}",
        })
        base = "sa_202612091200"
        # 记录在：claim 随机后缀不会命中旧 ID（旧 ID 文件被删也不复活）
        md_path.unlink()
        claimed = sector_env._claim_report_file(base)
        assert claimed is not None
        new_rid, _ = claimed
        assert new_rid != rid
        assert get_db().get_sector_analysis_report(rid)["md_path"] == str(md_path)
        # 清理
        get_db().delete_sector_analysis_report(rid)
        Path(sector_env.get_report_dir() / f"{new_rid}.md").unlink(missing_ok=True)

    def test_new_sector_id_fits_max_length_contract(self, sector_env):
        """随机后缀 ID 满足既有 max_length=32 与端点 pattern（响应可校验）。"""
        claimed = sector_env._claim_report_file(f"sa_{datetime.now():%Y%m%d%H%M}")
        assert claimed is not None
        rid, path = claimed
        assert len(rid) <= 32
        import re

        assert re.fullmatch(r"sa_\d{12}(_\d+|[a-hx]|\d+)?", rid)
        path.unlink(missing_ok=True)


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
                  pb_cal: str = "MRQ", source: str = "choice",
                  with_pe: bool = True, with_pb: bool = True) -> Dict[str, Any]:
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
        return snap

    def test_equivalent_same_day_choice_snapshot_is_reusable(self):
        from src.services.financial_analysis_service import _adopted_valuation_reusable

        assert _adopted_valuation_reusable(self._snapshot()) is True

    def test_non_today_observation_not_reusable(self):
        from src.services.financial_analysis_service import _adopted_valuation_reusable

        assert _adopted_valuation_reusable(self._snapshot(observed_at="2020-01-01")) is False

    def test_unknown_observation_time_not_reusable(self):
        from src.services.financial_analysis_service import _adopted_valuation_reusable

        assert _adopted_valuation_reusable(self._snapshot(observed_at="")) is False

    def test_non_choice_source_not_reusable(self):
        from src.services.financial_analysis_service import _adopted_valuation_reusable

        assert _adopted_valuation_reusable(self._snapshot(source="ifind")) is False

    def test_missing_caliber_or_reading_not_reusable(self):
        from src.services.financial_analysis_service import _adopted_valuation_reusable

        assert _adopted_valuation_reusable(self._snapshot(pe_cal="static")) is False
        assert _adopted_valuation_reusable(self._snapshot(with_pe=False)) is False
        assert _adopted_valuation_reusable({}) is False

    def test_snapshot_pe_pb_readable_by_score_dims_quality_path(self):
        """快照经 ``financial_field_quality``（_score_dims 消费路径）可读出
        PE/PB 合格读数——复用快照直接承载估值两项。"""
        from src.deep_research_dims.fundamental_dim import eligible_financial_value
        from src.services.financial_analysis_service import _adopted_valuation_reusable

        snap = self._snapshot()
        assert _adopted_valuation_reusable(snap)
        assert eligible_financial_value(snap, "pe_ratio") == 19.09
        assert eligible_financial_value(snap, "pb_ratio") == 6.19
