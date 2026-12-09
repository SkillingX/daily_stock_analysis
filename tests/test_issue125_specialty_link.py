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
from time import monotonic
from typing import Any, Dict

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

        def _stub_generate(code, name):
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
