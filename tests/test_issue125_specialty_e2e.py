# -*- coding: utf-8 -*-
"""issue #125 端到端：真实 HTTP/SSE → 三专项存档 → 固定版本链接与缺失状态。

loopback uvicorn + httpx 传输（``test_deep_research_lifecycle``/#124 同形态），
挂深研 + 基本面 + 财务 + 板块四个 router；SQLite、报告存档、模板渲染、按 ID
读取/下载、维度子报告切分、日缓存全部真实执行。生成走**独立 HTTP POST**（验
收口径），外部取数用固定输入替代（零出站）：

- 财务：patch ``_safe_fundamental``/``_fetch_annual_series``/``_fetch_quarterly_
  current``（固定序列），``_score_dims``/渲染/存档/同日去重/ID 分配真实执行；
- 板块：patch ``compose_report`` 为既有合法载荷构造器（``_valid_payload``），
  校验/写档/GET 与 ``ReportBudget`` 总截止真实执行——预算超时分支由慢取数 +
  小预算真实驱动（不以替身直接返回 timeout）；
- 基本面：沿用 #124 形态（固定零出站上下文 + 固定合格 business 研究）；
- 双轨编排只替换昂贵维度构建，真实 wrapper、生产准入判定 ``_fund_specialty_
  admitted``、真实 ``_link_specialty`` 三专项链接、真实 ``build_view``/
  ``render_markdown`` 全部执行。

覆盖：三链接同版可读、财务两种资格（等价复用少一笔取数 / 不匹配走生成）、
板块真实预算超时（主报告照常交付 + 未生成状态）、停止后晚到不关联、日缓存
重放原三版本、强刷新版本与旧深研不漂移、删除后新 ID、缺正文 404、发布主文
去重（详文进子报告，核验语义与行业基率保留主报告）。
"""
from __future__ import annotations

import re
import socket
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, Iterator, Tuple
from uuid import uuid4

import httpx
import pytest
import uvicorn

from tests.test_issue124_specialty_e2e import _done, _post_full_sse, _sse_events
from tests.test_sector_analysis_schemas import _valid_payload

# fixture 会把 `_safe_fundamental` 换成零出站替身；同轮估值测试恢复真实实现
# （import 时的引用先于任何 patch）。
from src.deep_research_dims import context as _context_for_real

_REAL_SAFE_FUNDAMENTAL = _context_for_real._safe_fundamental

_FD_RE = re.compile(r"/fundamentals\?report=(fd_\d{12}(?:_\d+)?)")
_FA_RE = re.compile(r"/financial-analysis\?report=(fa_\d{14}(?:_\d+)?)")
_SA_RE = re.compile(r"/sector-analysis\?report=(sa_\d{12}(?:_\d+|[a-hx]|\d+)?)")


def _full_dim_payloads() -> Dict[str, Dict[str, Any]]:
    """18 维最小可渲染 payload；fundamental 带健康分详文与**固定数值/财期/
    来源的财务核验**（正向断言增强，issue #125 复审）；sector 带非占位行业
    基率及依据。"""
    from tests.test_issue124_specialty_e2e import _full_dim_payloads as _base

    payloads = _base()
    payloads["fundamental"]["health_score"] = 72.0

    def _field(value: float, source: str, observed_at: str) -> Dict[str, Any]:
        return {
            "reading": {"source": source, "value": value, "caliber": "TTM",
                        "unit": "multiple", "observed_at": observed_at,
                        "period": "2026-12-09", "period_basis": "unknown"},
            "quality": {"status": "unverified"},
            "rule_eligible": True,
        }

    payloads["fundamental"]["data_quality"] = {
        "state": "complete", "obtained_count": 6, "rule_usable_count": 6,
        "health_components": 5, "warnings": [],
        "fields": {
            "pe_ratio": _field(19.09, "choice", "2026-12-09"),
            "pb_ratio": _field(6.19, "choice", "2026-12-09"),
            "roe": {"reading": {"source": "choice", "value": 30.5, "caliber": "unknown",
                                "unit": "percentage_point", "observed_at": "2026-12-09",
                                "period": "2026-09-30", "period_basis": "unknown"},
                    "quality": {"status": "unverified"}, "rule_eligible": True},
        },
    }
    payloads["sector"]["base_rate"] = 0.55
    payloads["sector"]["base_rate_basis"] = "industry_base_rate:白酒（表 v1.0，21 个行业）"
    payloads["sector"]["sector_hint"] = "白酒"
    return payloads


def _make_fake_inner(observed: Dict[str, Any]):
    """合成 dims 的 ``_run_dual_track`` 替身：三专项链接用生产实现。"""

    def fake_inner(
        stock_code, stock_name, llm_adapter, progress_callback=None, explore_max_steps=8,
        force_refresh=False, dims_filter=None, skip_narrations=False, write_cache=True,
        cache_exclude=None, report_id=None, pre_render=None, pre_specialty=None,
    ):
        from src.agent.deep_research.orchestrator import (
            DualTrackResult,
            _fund_specialty_admitted,
            _link_specialty,
            current_research,
        )
        from src.deep_research_dims.render import build_view, render_markdown
        from src.schemas.deep_research_dims import parse_dim

        observed["dual_track_calls"] += 1
        run = current_research.get()
        payloads = _full_dim_payloads()
        dims_env = {dim_id: parse_dim(dim_id, payload) for dim_id, payload in payloads.items()}
        if run is not None:
            run.dimensions = dims_env
            run.context = observed["ctx"]  # 生产主流程 stage-0 同位置（run.context = ctx）
            observed["run"] = run
        if pre_specialty is not None:
            pre_specialty(run)
        fund_specialty = financial_specialty = sector_specialty = None
        if _fund_specialty_admitted(report_id, dims_filter):
            fund_specialty = _link_specialty("fund", stock_code, stock_name, force_refresh, run)
            financial_specialty = _link_specialty("financial", stock_code, stock_name, force_refresh, run)
            sector_specialty = _link_specialty("sector", stock_code, stock_name, force_refresh, run)
        if run is not None:
            observed["parent_ctx_restored"] = current_research.get() is run
        if pre_render is not None:
            pre_render(run)
        view = build_view(
            stock_name, stock_code, "2026-12-09T12:00:00", [], dims_env, [],
            report_id=str(report_id or ""),
            fund_specialty=fund_specialty,
            financial_specialty=financial_specialty,
            sector_specialty=sector_specialty,
        )
        return DualTrackResult(
            success=True, status="success", markdown=render_markdown(view),
            dims=dims_env,
            dims_payload={key: env.model_dump(mode="json") for key, env in dims_env.items()},
            total_steps=1, provider="fixture",
        )

    return fake_inner


@pytest.fixture
def specialty_http(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> Iterator[Tuple[str, Dict[str, Any]]]:
    """loopback 深研 + 三专项服务（固定维度/取数输入，业务边界真实执行，零出站）。"""
    from src.agent.deep_research import orchestrator
    from src.deep_research_dims import context as context_mod
    from src.services import deep_research_service as service
    from src.services import financial_analysis_service as financial_service
    from src.services import fundamentals_service
    from src.services import sector_analysis_service as sector_service
    from src.storage import DatabaseManager
    import src.storage as storage_mod
    from api.v1.endpoints import deep_research, financial_analysis, fundamentals, sector_analysis

    cfg = __import__("src.config", fromlist=["get_config"]).get_config()
    monkeypatch.setattr(cfg, "deep_research_engine", "dual_track")
    monkeypatch.setattr(cfg, "deep_research_timeout_seconds", 120.0)
    monkeypatch.setattr(cfg, "litellm_model", "openai/fixture")
    monkeypatch.setattr(cfg, "agent_litellm_model", "openai/fixture")
    monkeypatch.setattr(cfg, "llm_model_list", [])
    monkeypatch.setattr(cfg, "is_agent_available", lambda: True)
    monkeypatch.setattr(service, "_dual_track_adapter", SimpleNamespace())
    monkeypatch.setattr(service, "_DEEP_RESEARCH_DIR", tmp_path / "reports")
    monkeypatch.setattr(service, "_report_cache", {})
    monkeypatch.setattr(DatabaseManager, "_instance", None)
    database = DatabaseManager(f"sqlite:///{tmp_path / 'reports.sqlite'}")
    monkeypatch.setattr(service, "get_db", lambda: database)
    monkeypatch.setattr(storage_mod, "get_db", lambda: database)
    monkeypatch.setattr(fundamentals, "get_db", lambda: database)
    monkeypatch.setattr(financial_analysis, "get_db", lambda: database)
    monkeypatch.setattr(sector_analysis, "get_db", lambda: database)
    for svc, sub in ((fundamentals_service, "fundamentals"),
                     (financial_service, "financial_analysis"),
                     (sector_service, "sector_analysis")):
        monkeypatch.setattr(svc, "_REPORT_DIR", tmp_path / sub)

    observed: Dict[str, Any] = {"dual_track_calls": 0, "annual_fetches": 0, "composes": 0}

    # ── 基本面独立入口：固定零出站上下文 + 固定合格 business 研究 ──
    ctx = SimpleNamespace(stock_code="600519", fundamental={}, quote={"price": 50.0},
                          stock_name="样本", limitations=[], as_of="2026-12-09T12:00:00",
                          history=[])
    monkeypatch.setattr(context_mod, "build_shared_context", lambda *args, **kwargs: ctx)
    observed["ctx"] = ctx
    from tests.test_issue124_specialty_e2e import _BUSINESS_PAYLOAD

    monkeypatch.setattr(fundamentals_service, "_research_dim",
                        lambda *args, **kwargs: dict(_BUSINESS_PAYLOAD))

    # ── 财务独立入口：固定序列/季报/快照（取数计数真实可观测），评分/渲染/存档真实 ──
    from tests.test_financial_analysis_module import FAKE_ANALYSIS

    financial_series: Dict[str, Any] = {}

    def _fake_annual(code: str, limit: int = 4) -> Dict[str, Any]:
        observed["annual_fetches"] += 1
        return dict(financial_series.setdefault("series", {"years": [], "listed_at": None}))

    monkeypatch.setattr(financial_service, "_fetch_annual_series", _fake_annual)
    monkeypatch.setattr(financial_service, "_fetch_quarterly_current",
                        lambda code, **kwargs: None)
    monkeypatch.setattr(context_mod, "_safe_fundamental", lambda code, ctx, adopted_valuation=None: {})

    def _fake_score(series, fund, quarterly=None):
        from src.config import get_config
        from src.services.financial_analysis_service import _annual_source_expectation

        analysis = {**FAKE_ANALYSIS, "data_contract": get_config().financial_cache_contract,
                    "analysis_version": financial_service._ANALYSIS_VERSION,
                    "annual_routing": _annual_source_expectation("600519"),
                    "completeness": "complete"}
        return {**analysis, "gaps": []}

    monkeypatch.setattr(financial_service, "_score_dims", _fake_score)

    # ── 板块独立入口：合法载荷构造器进真实校验/写档/GET；预算机制真实执行 ──
    real_compose = sector_service.compose_report

    def _fake_compose(code, name, *, budget):
        observed["composes"] += 1
        time.sleep(0.05)  # 真实经过 bounded 取数钟摆之外的主流程（渲染前仍有提交边界）
        return _valid_payload()

    monkeypatch.setattr(sector_service, "compose_report", _fake_compose)

    monkeypatch.setattr(orchestrator, "_run_dual_track", _make_fake_inner(observed))
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    app = __import__("fastapi").FastAPI()
    app.include_router(deep_research.router, prefix="/api/v1/deep-research")
    app.include_router(fundamentals.router, prefix="/api/v1/fundamentals")
    app.include_router(financial_analysis.router, prefix="/api/v1/financial-analysis")
    app.include_router(sector_analysis.router, prefix="/api/v1/sector-analysis")
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    port = listener.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, log_level="error", lifespan="off"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
    thread.start()
    deadline = time.monotonic() + 5
    while not server.started:
        assert time.monotonic() < deadline
        time.sleep(0.01)
    try:
        yield f"http://127.0.0.1:{port}", observed
    finally:
        server.should_exit = True
        thread.join(timeout=5)
        listener.close()
        database._engine.dispose()


def _generate(client: httpx.Client, path: str, **params: Any) -> Dict[str, Any]:
    response = client.post(f"/api/v1/{path}/generate", params=params)
    assert response.status_code == 200, (path, response.status_code, response.text[:300])
    return response.json()


def _full_sse(client: httpx.Client, **extra: Any) -> Dict[str, Any]:
    return _done(_sse_events(_post_full_sse(client, {
        "stock_code": "600519", "stock_name": "样本", "run_id": uuid4().hex, **extra,
    })))


def _deep_report_markdown(base: str, report_id: str) -> str:
    detail = httpx.get(f"{base}/api/v1/deep-research/reports/{report_id}", timeout=15, trust_env=False)
    assert detail.status_code == 200, detail.text[:300]
    return detail.json()["data"]["markdown"]


class TestThreeSpecialtiesLinked:
    def test_full_deep_research_links_three_specialties_through_http_and_sse(
        self, specialty_http: Tuple[str, Dict[str, Any]],
    ) -> None:
        base, observed = specialty_http
        with httpx.Client(base_url=base, timeout=60, trust_env=False) as client:
            fd = _generate(client, "fundamentals", stock_code="600519", stock_name="样本")["report_id"]
            fa = _generate(client, "financial-analysis", stock_code="600519", stock_name="样本")["report_id"]
            sa = _generate(client, "sector-analysis", stock_code="600519", stock_name="样本")["report_id"]
            assert fd and fa and sa
            fetches_before = observed["annual_fetches"]
            sectors_before = client.get("/api/v1/sector-analysis/reports").json()["total"]
            done = _full_sse(client)
            assert done["status"] == "success"
            markdown = done["markdown"]
            # 财务同日合资格档案复用：深研期间零新增年报取数（少一笔外部调用）
            assert observed["annual_fetches"] == fetches_before
            assert _FD_RE.findall(markdown) == [fd]
            assert _FA_RE.findall(markdown) == [fa]
            # 板块沿现有流程生成（v2 无同日去重，不把时点敏感的行业证据标成等价）：
            # 深研内新存档一份，独立入口历史 +1
            sa_linked = _SA_RE.findall(markdown)
            assert len(sa_linked) == 1 and sa_linked[0] != sa
            assert client.get("/api/v1/sector-analysis/reports").json()["total"] == sectors_before + 1
            # 三个已关联版本的详情与 Markdown 附件来自同一份存档。
            for path, rid in (("fundamentals", fd), ("financial-analysis", fa),
                              ("sector-analysis", sa_linked[0])):
                url = f"/api/v1/{path}/reports/{rid}"
                detail = client.get(url)
                assert detail.status_code == 200
                body = detail.json()["data"]["markdown"]
                download_url = f"{url}/markdown?download=1"
                if path in {"fundamentals", "financial-analysis"}:
                    link = re.search(r"\[下载 Markdown\]\(([^)]+)\)", body)
                    assert link is not None
                    download_url = link[1]
                download = client.get(download_url)
                assert download.status_code == 200 and body == download.text
                assert "attachment" in download.headers["content-disposition"]

            report_url = f"/api/v1/deep-research/reports/{done['report_id']}"
            detail = client.get(report_url)
            download = client.get(f"{report_url}/markdown?download=1")
            assert detail.status_code == download.status_code == 200
            assert detail.json()["data"]["markdown"] == download.text
            subreport = client.get(f"{report_url}/dims/business")
            attached_subreport = client.get(f"{report_url}/dims/business?download=1")
            assert subreport.status_code == attached_subreport.status_code == 200
            assert "样本（600519）" in subreport.text and "存档时间" in subreport.text
            assert subreport.text == attached_subreport.text

    def test_main_publishes_deduped_detail_keeps_verification_semantics(
        self, specialty_http: Tuple[str, Dict[str, Any]],
    ) -> None:
        base, observed = specialty_http
        with httpx.Client(base_url=base, timeout=60, trust_env=False) as client:
            done = _full_sse(client)
            report_id = done["report_id"]
            # SSE done 与详情入口同一展示口径（normalize 剥 dim 注释行）
            published = _deep_report_markdown(base, str(report_id))
            # 财务详文（健康分）从发布主文去除（财务专项已关联 + 维度正常完成）
            assert "**72.0/100**" not in published
            # 本轮口径证据保留主报告（正向断言，issue #125 复审）：财务核验
            # 固定数值/财期/来源 + 非占位行业基率及依据 + 三专项入口段
            assert "取得 6/6" in published
            assert "19.09" in published and "6.19" in published
            assert "choice" in published and "2026-12-09" in published
            assert "行业基率：0.55" in published
            assert "industry_base_rate:白酒" in published
            assert "财务专项报告" in published
            assert "板块专项报告" in published
            # 维度子报告保留详文（完整文派生）
            service_dir = Path(__import__("src.services.deep_research_service", fromlist=["_DEEP_RESEARCH_DIR"])._DEEP_RESEARCH_DIR)
            dim_files = list(service_dir.glob(f"{report_id}_dim_fundamental.md"))
            assert dim_files, sorted(p.name for p in service_dir.glob(f"{report_id}_dim_*"))
            assert "**72.0/100**" in dim_files[0].read_text(encoding="utf-8")


class TestSectorBudgetTimeout:
    def test_sector_budget_timeout_delivers_main_report_with_not_generated(
        self, specialty_http: Tuple[str, Dict[str, Any]], monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """真板块预算分支：小预算 + 慢取数驱动 ``ReportBudget`` 总截止——板块未
        生成、主报告与已归档财务/基本面照常交付。"""
        from src.config import get_config
        from src.services import sector_analysis_service as sector_service

        monkeypatch.setattr(type(get_config()), "sector_analysis_report_timeout_seconds",
                            property(lambda self: 0.3))
        base, observed = specialty_http
        with httpx.Client(base_url=base, timeout=60, trust_env=False) as client:
            fa = _generate(client, "financial-analysis", stock_code="600519", stock_name="样本")["report_id"]

            real_compose = sector_service.compose_report

            def _slow_compose(code, name, *, budget):
                time.sleep(1.0)  # 超过板块总预算：提交边界真实 expired
                return _valid_payload()

            monkeypatch.setattr(sector_service, "compose_report", _slow_compose)
            done = _full_sse(client)
            monkeypatch.setattr(sector_service, "compose_report", real_compose)
            assert done["status"] == "success"
            markdown = done["markdown"]
            assert "📊 板块专项报告：**未生成**" in markdown
            assert "板块专项预算超时" in markdown
            # 已归档财务与基本面不受拖累，链接照常
            assert _FA_RE.findall(markdown) == [fa]
            assert _FD_RE.search(markdown)
            # 板块本轮未存档（历史列表无新增）
            sectors = client.get("/api/v1/sector-analysis/reports", params={"stock_code": "600519"}).json()
            assert sectors["total"] == 0

    def test_late_sector_result_not_adopted_after_stop(
        self, specialty_http: Tuple[str, Dict[str, Any]], monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """板块生成期间父 run 停止：存档保留在独立入口，本轮不采纳（晚到不关联）。"""
        from src.services import sector_analysis_service as sector_service

        base, observed = specialty_http
        with httpx.Client(base_url=base, timeout=60, trust_env=False) as client:
            real_compose = sector_service.compose_report

            def _compose_stop_then_slow(code, name, *, budget):
                run = observed.get("run")
                if run is not None:
                    run.stop("cancelled")  # 慢生成期间用户取消
                time.sleep(0.2)  # 晚到：完成时 run 已停止
                return _valid_payload()

            monkeypatch.setattr(sector_service, "compose_report", _compose_stop_then_slow)
            done = _full_sse(client)
            monkeypatch.setattr(sector_service, "compose_report", real_compose)
            # run 停止 → 真实 wrapper 冻结渲染（partial）：已采纳的基本面/财务
            # 状态经 run 快照如实呈现；板块（慢生成中被取消）按等待时点如实
            # 呈现「未生成」缺口（#123，已尝试不退化为无行）——「未及采纳」
            # （完成在先）或「未完成」（窗口内未等到）均为真实终态
            assert done["status"] == "partial"
            markdown = done["markdown"]
            assert "📊 板块专项报告：**未生成**（研究已停止，板块专项" in markdown
            assert ("未及采纳" in markdown) or ("未完成" in markdown)
            assert _FD_RE.search(markdown) and _FA_RE.search(markdown)
            # 板块存档本身保留（独立入口可见）
            sectors = client.get("/api/v1/sector-analysis/reports", params={"stock_code": "600519"}).json()
            assert sectors["total"] == 1


class TestFinancialBudgetBoundary:
    def test_late_scoring_tail_over_specialty_deadline_keeps_main_report(
        self, specialty_http: Tuple[str, Dict[str, Any]], monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """真实等待反例（issue #125 复审）：评分托段晚于专项截止（父截止-收尾
        余量）但早于父截止——晚到存档按独立档案规则保留，本轮不关联，主报
        告照常完成且无晚到财务链接；先完成的基本面仍可查看。"""
        from src.config import get_config
        from src.services import financial_analysis_service as financial_service

        # 父预算 33s → 专项窗口 = 父截止 - 30s 收尾余量 ≈ 3s
        monkeypatch.setattr(type(get_config()), "deep_research_timeout_seconds",
                            property(lambda self: 33.0))
        base, observed = specialty_http
        with httpx.Client(base_url=base, timeout=60, trust_env=False) as client:
            fd = _generate(client, "fundamentals", stock_code="600519", stock_name="样本")["report_id"]
            sectors_before = client.get("/api/v1/sector-analysis/reports").json()["total"]

            real_score = financial_service._score_dims
            started = time.monotonic()

            def _slow_score(*args: Any, **kwargs: Any):
                time.sleep(3.5)  # 超过 ~3s 专项窗口（评分托底晚到）
                return real_score(*args, **kwargs)

            monkeypatch.setattr(financial_service, "_score_dims", _slow_score)
            done = _full_sse(client)
            elapsed = time.monotonic() - started
            monkeypatch.setattr(financial_service, "_score_dims", real_score)
            assert done["status"] == "success"
            markdown = done["markdown"]
            # 无晚到财务链接；财务显示未生成（预算超时）
            assert _FA_RE.findall(markdown) == []
            assert "📊 财务专项报告：**未生成**" in markdown
            assert "财务专项预算超时" in markdown
            # 先完成的基本面链接仍可查看
            assert _FD_RE.findall(markdown) == [fd]
            detail = client.get(f"/api/v1/fundamentals/reports/{fd}")
            assert detail.status_code == 200
            # 晚到存档按独立档案规则保留（财务历史可见，本轮未关联）
            financials = client.get(
                "/api/v1/financial-analysis/reports", params={"stock_code": "600519"},
            ).json()
            assert financials["total"] == 1
            # 主报告在专项窗口附近返回（不是等满父预算）
            assert elapsed < 10.0
            # 板块窗口已被财务晚到消耗（剩余 < 收尾余量）：收尾余量保护下
            # 专项不启动，板块历史无新增
            assert client.get("/api/v1/sector-analysis/reports").json()["total"] == sectors_before
            assert "剩余预算优先保留主研收尾" in markdown


class TestFinancialEligibility:
    def test_equal_evidence_reuses_and_mismatch_regenerates_via_http(
        self, specialty_http: Tuple[str, Dict[str, Any]], monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """财务两种资格（真实 HTTP POST）：同资格同日复用 already_exists；
        路由资格变化 → 不复用、重新取数生成新档。"""
        from src.services import financial_analysis_service as financial_service

        base, observed = specialty_http
        with httpx.Client(base_url=base, timeout=60, trust_env=False) as client:
            first = _generate(client, "financial-analysis", stock_code="600519", stock_name="样本")
            assert first["report_id"] and first["status"] == "success"
            fetches_after_first = observed["annual_fetches"]
            second = _generate(client, "financial-analysis", stock_code="600519", stock_name="样本")
            assert second["report_id"] == first["report_id"]
            assert second["status"] == "already_exists"
            # 同资格复用不重新取数
            assert observed["annual_fetches"] == fetches_after_first

            original_expectation = financial_service._annual_source_expectation

            def _other_expectation(code: str) -> str:
                return "changed-routing"

            monkeypatch.setattr(financial_service, "_annual_source_expectation", _other_expectation)
            third = _generate(client, "financial-analysis", stock_code="600519", stock_name="样本")
            monkeypatch.setattr(financial_service, "_annual_source_expectation", original_expectation)
            # 资格不匹配：同日候选不命中 → 重新取数生成新版本
            assert third["report_id"] and third["report_id"] != first["report_id"]
            assert third["status"] == "success"
            assert observed["annual_fetches"] == fetches_after_first + 1

    def test_deep_research_financial_eligibility_with_empty_history(
        self, specialty_http: Tuple[str, Dict[str, Any]], monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """空专项历史时的同轮资格：首轮深研真实生成（generated，本轮事实）；
        日缓存未命中的普通深研（如重启后）复用同资格档案（linked，零新增取
        数）；深研强刷另建版本；资格不匹配的深研走不等价重取。"""
        from src.services import deep_research_service as service
        from src.services import financial_analysis_service as financial_service

        base, observed = specialty_http
        with httpx.Client(base_url=base, timeout=60, trust_env=False) as client:
            reports = client.get("/api/v1/financial-analysis/reports").json()
            assert reports["total"] == 0  # 空历史
            # 首轮深研：财务专项真实生成（generated = 本轮新档案）
            done1 = _full_sse(client)
            assert done1["status"] == "success"
            fa1 = _FA_RE.findall(done1["markdown"])
            assert len(fa1) == 1
            assert observed["annual_fetches"] == 1  # 本轮真实取数
            detail = client.get("/api/v1/financial-analysis/reports", params={"stock_code": "600519"}).json()
            assert detail["data"][0]["id"] == fa1[0]

            # 日缓存未命中的普通深研（清进程缓存模拟重启）：财务同资格档案
            # 复用（linked，零新增取数）
            monkeypatch.setattr(service, "_report_cache", {})
            fetches_before = observed["annual_fetches"]
            done2 = _full_sse(client)
            assert done2.get("cache_hit") is not True
            assert _FA_RE.findall(done2["markdown"]) == fa1
            assert observed["annual_fetches"] == fetches_before

            # 深研强刷：本次涉及的专项重新生成（另建版本，旧档案保留）
            done3 = _full_sse(client, force_refresh=True)
            fa3 = _FA_RE.findall(done3["markdown"])
            assert fa3 and fa3 != fa1
            assert observed["annual_fetches"] == fetches_before + 1

            # 资格不匹配的普通深研：不等价 → 重取新档
            original_expectation = financial_service._annual_source_expectation

            def _other_expectation(code: str) -> str:
                return "changed-routing"

            monkeypatch.setattr(financial_service, "_annual_source_expectation", _other_expectation)
            monkeypatch.setattr(service, "_report_cache", {})
            done4 = _full_sse(client)
            monkeypatch.setattr(financial_service, "_annual_source_expectation", original_expectation)
            fa4 = _FA_RE.findall(done4["markdown"])
            assert fa4 and fa4 != fa3  # 不等价重取生成新版本
            assert observed["annual_fetches"] == fetches_before + 2


class TestSameRunValuationReuse:
    def test_same_run_valuation_reuse_omits_choice_valuation_batch(
        self, specialty_http: Tuple[str, Dict[str, Any]], monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """同轮估值批次窄复用（issue #125）：等价快照（同证券/同日观测/口径/
        同一真实 Choice 来源，含 MV 整批）→ 财务专项内 `_safe_fundamental`
        真实执行、聚合请求带 omit=(PETTM,PB,MV)（省估值批次出站）；不等价
        反例（观测日非同日）omit 为空、批次照查；年报序列两轮都单独取。"""
        from datetime import date

        from data_provider.cross_source_validator import AnchorReading, adopted_field_record
        from src.deep_research_dims import dim_cache
        from src.services import deep_research_service as service

        base, observed = specialty_http

        def snapshot(observed_at: str | None = None) -> Dict[str, Any]:
            when = observed_at or date.today().isoformat()
            # 键名与 stage-0 `_safe_fundamental` 产物一致（pe_ttm/pb/market_cap，
            # money anchor 带币种标记）
            return {"pe_ttm": 19.09, "pb": 6.19, "market_cap": 2.1e12, "stock_name": "样本",
                    "field_meta": {
                        "pe_ratio": adopted_field_record(
                            "pe_ratio", AnchorReading("choice", 19.09, caliber="TTM", unit="multiple", observed_at=when)),
                        "pb_ratio": adopted_field_record(
                            "pb_ratio", AnchorReading("choice", 6.19, caliber="MRQ", unit="multiple", observed_at=when)),
                        "total_mv": adopted_field_record(
                            "total_mv", AnchorReading("choice", 2.1e12, caliber="total_market_cap",
                                                      unit="currency_base", currency="CNY", observed_at=when)),
                    }}

        cfg = __import__("src.config", fromlist=["get_config"]).get_config()
        monkeypatch.setattr(cfg, "data_source_profile", "choice")  # 谓词语义即 Choice 来源
        monkeypatch.setattr(dim_cache, "load_snapshot", lambda *a, **k: None)  # 缓存不在被测范围
        monkeypatch.setattr(dim_cache, "save_snapshot", lambda *a, **k: None)
        observed_counts: Dict[str, Any] = {"aggregations": 0, "omits": []}
        raw_context = {
            "stock_name": "样本", "source": "choice", "errors": [],
            "valuation": {"status": "ok", "errors": [],
                          "data": {"pe_ratio": 19.09, "pb_ratio": 6.19, "total_mv": 2.1e12},
                          "field_meta": {}},
            "growth": {"status": "ok", "errors": [], "data": {}, "field_meta": {}},
            "boards": {"status": "failed", "errors": [], "data": {}, "field_meta": {}},
            "research": {}, "cross_validation": None,
        }

        from data_provider.base import DataFetcherManager

        def counting_get(self, code, budget_seconds=None, include_sector_flows=True, valuation_omit=()):
            observed_counts["aggregations"] += 1
            observed_counts["omits"].append(valuation_omit)
            return dict(raw_context)

        monkeypatch.setattr(DataFetcherManager, "get_fundamental_context", counting_get)
        # 恢复真实 `_safe_fundamental`（fixture 替身会掩盖 omit 传递链）
        from src.deep_research_dims import context as context_mod

        monkeypatch.setattr(context_mod, "_safe_fundamental", _REAL_SAFE_FUNDAMENTAL)
        with httpx.Client(base_url=base, timeout=60, trust_env=False) as client:
            assert client.get("/api/v1/financial-analysis/reports").json()["total"] == 0  # 空历史
            observed["ctx"].fundamental = snapshot()
            fetches0 = observed["annual_fetches"]
            done = _full_sse(client)
            fa1 = _FA_RE.findall(done["markdown"])[0]
            # 同轮等价：`_safe_fundamental` 真实执行，聚合请求带估值批次 omit
            assert observed_counts["omits"] == [("PETTM", "PB", "MV")]
            assert observed["annual_fetches"] == fetches0 + 1  # 年报序列仍单独取
            detail = client.get(f"/api/v1/financial-analysis/reports/{fa1}")
            assert detail.status_code == 200
            assert "19.09" in detail.json()["data"]["markdown"]  # 快照估值进报告

            # 不等价反例（快照观测日非今天）：删掉同日档案使财务走真实生成——
            # 资格不确认 → 聚合请求不带估值 omit（批次照查）
            assert client.delete(f"/api/v1/financial-analysis/reports/{fa1}").status_code == 200
            monkeypatch.setattr(service, "_report_cache", {})
            observed["ctx"].fundamental = snapshot(observed_at="2020-01-01")
            fetches1 = observed["annual_fetches"]
            done2 = _full_sse(client)
            fa2 = _FA_RE.findall(done2["markdown"])[0]
            assert fa2 != fa1
            assert observed_counts["omits"][-1] == ()  # 反例批次照查
            assert observed["annual_fetches"] == fetches1 + 1


class TestSameDayCacheAndRefresh:
    def test_day_cache_replays_original_three_versions(
        self, specialty_http: Tuple[str, Dict[str, Any]],
    ) -> None:
        base, observed = specialty_http
        with httpx.Client(base_url=base, timeout=60, trust_env=False) as client:
            done1 = _full_sse(client)
            markdown1 = done1["markdown"]
            fd, fa, sa = _FD_RE.findall(markdown1)[0], _FA_RE.findall(markdown1)[0], _SA_RE.findall(markdown1)[0]
            done2 = _full_sse(client)
            assert done2.get("cache_hit") is True
            assert done2["report_id"] == done1["report_id"]
            assert done2["status"] == done1["status"]
            # 原始三条版本与状态重放：链接集合不变，无新增专项生成
            assert _FD_RE.findall(done2["markdown"]) == [fd]
            assert _FA_RE.findall(done2["markdown"]) == [fa]
            assert _SA_RE.findall(done2["markdown"]) == [sa]
            assert observed["dual_track_calls"] == 1

    def test_force_refresh_creates_new_versions_old_report_unchanged(
        self, specialty_http: Tuple[str, Dict[str, Any]],
    ) -> None:
        base, observed = specialty_http
        with httpx.Client(base_url=base, timeout=60, trust_env=False) as client:
            done1 = _full_sse(client)
            old_md = _FD_RE.findall(done1["markdown"])[0], _FA_RE.findall(done1["markdown"])[0], _SA_RE.findall(done1["markdown"])[0]
            old_report_id = done1["report_id"]
            done2 = _full_sse(client, force_refresh=True)
            assert done2.get("cache_hit") is not True
            new_md = _FD_RE.findall(done2["markdown"])[0], _FA_RE.findall(done2["markdown"])[0], _SA_RE.findall(done2["markdown"])[0]
            assert new_md[1] != old_md[1]  # 财务强刷生成新版本
            assert new_md[2] != old_md[2]  # 板块新存档新 ID
            assert done2["report_id"] != old_report_id
            # 旧深研仍指向原版（不漂移）：链接只指向旧财务/板块版本
            old_deep = _deep_report_markdown(base, str(old_report_id))
            assert _FA_RE.findall(old_deep) == [old_md[1]]
            assert _SA_RE.findall(old_deep) == [old_md[2]]


class TestArchiveIdentityAndBodyContract:
    def test_regenerate_after_delete_uses_new_id_and_missing_body_404(
        self, specialty_http: Tuple[str, Dict[str, Any]],
    ) -> None:
        base, observed = specialty_http
        with httpx.Client(base_url=base, timeout=60, trust_env=False) as client:
            # 财务：删除后随即生成使用新 ID（旧链接打开的是同一正文）
            first = _generate(client, "financial-analysis", stock_code="600519", stock_name="样本")["report_id"]
            assert client.delete(f"/api/v1/financial-analysis/reports/{first}").status_code == 200
            second = _generate(client, "financial-analysis", stock_code="600519", stock_name="样本")["report_id"]
            assert second != first
            # 板块同构
            sector_first = _generate(client, "sector-analysis", stock_code="600519", stock_name="样本")["report_id"]
            assert client.delete(f"/api/v1/sector-analysis/reports/{sector_first}").status_code == 200
            sector_second = _generate(client, "sector-analysis", stock_code="600519", stock_name="样本")["report_id"]
            assert sector_second != sector_first

            # 空壳档案（记录在而文件失）按各模块既有合同区分：
            # 财务对齐基本面 #124 契约 → 404（版本已删除同语义）；
            # 板块保留既有 500 明确缺失语义（与真实删除不同状态，历史合同固定）
            from src.storage import get_db

            orphan_id = "fa_20991231000000_1"
            get_db().save_financial_analysis_report({
                "id": orphan_id, "stock_code": "600519", "stock_name": "样本",
                "md_path": "/nonexistent/ghost.md", "health_score": 70.0, "analysis_json": "{}",
            })
            detail = client.get(f"/api/v1/financial-analysis/reports/{orphan_id}")
            assert detail.status_code == 404
            download = client.get(f"/api/v1/financial-analysis/reports/{orphan_id}/markdown")
            assert download.status_code == 404
            sector_orphan = "sa_20991231000000"
            get_db().save_sector_analysis_report({
                "id": sector_orphan, "stock_code": "600519", "stock_name": "样本",
                "md_path": "/nonexistent/ghost.md", "sector_score": None, "analysis_json": "{}",
            })
            sector_detail = client.get(f"/api/v1/sector-analysis/reports/{sector_orphan}")
            assert sector_detail.status_code == 500
            assert "存档不完整" in sector_detail.text
            sector_download = client.get(f"/api/v1/sector-analysis/reports/{sector_orphan}/markdown")
            assert sector_download.status_code == 404
            # 真实删除（无记录）→ 两模块 404 回模块默认视图
            assert client.get("/api/v1/financial-analysis/reports/fa_20990101000000").status_code == 404
            assert client.get("/api/v1/sector-analysis/reports/sa_20990101000000").status_code == 404


class TestFinancialSaveFailureBoundary:
    """issue #159 验收：财务真实预占后 SQLite 持久化失败——本请求预占被
    释放，无假记录、历史/预存文件不受影响。板块既有
    ``test_save_failure_visible_no_record_no_orphan_file`` 覆盖对应路径，
    财务侧此处经同一 specialty_http 真实文件/SQLite 链路补齐。"""

    def test_save_false_after_claim_releases_reservation(
        self, specialty_http: Tuple[str, Dict[str, Any]],
    ) -> None:
        base, observed = specialty_http
        with httpx.Client(base_url=base, timeout=60, trust_env=False) as client:
            hist = _generate(client, "financial-analysis", stock_code="600519",
                             stock_name="样本", force_refresh="true")["report_id"]
            assert hist
            from src.services import financial_analysis_service
            from src.storage import FinancialAnalysisReport, get_db

            reports_dir = financial_analysis_service.get_report_dir()
            foreign = reports_dir / "fa_20991231000000_42.md"  # 他人文件（无记录）
            foreign.write_text("他人存档", encoding="utf-8")
            files_before = sorted(p.name for p in reports_dir.glob("fa_*.md"))

            # 真实 SQLite 写入失败（替代旧 save mock）：历史报告先落库，再装
            # BEFORE INSERT RAISE(ABORT) 触发器——后续真实 INSERT 事务在此
            # 处中止，沿生产 save→失败边界收敛，不经替身方法。
            database = get_db()
            with database._engine.begin() as conn:
                conn.exec_driver_sql(
                    f"CREATE TRIGGER fixture_block_financial_insert BEFORE INSERT "
                    f"ON {FinancialAnalysisReport.__tablename__} "
                    "BEGIN SELECT RAISE(ABORT, 'fixture: financial save failure'); END"
                )
            resp = client.post("/api/v1/financial-analysis/generate",
                               params={"stock_code": "600519", "stock_name": "样本",
                                       "force_refresh": "true"})
            assert resp.status_code == 200, resp.text[:300]
            out = resp.json()
            assert out["status"] == "failed"
            assert out["report_id"] is None  # 落库失败不给 ID
            assert out["markdown"].strip()  # 正文仍如实返回产物

            # 无假记录：列表仍是历史一条；失败请求的预占文件已清理（无孤儿）
            assert client.get("/api/v1/financial-analysis/reports").json()["total"] == 1
            assert sorted(p.name for p in reports_dir.glob("fa_*.md")) == files_before
            assert foreign.read_text(encoding="utf-8") == "他人存档"
            # 历史版本同一正文可读（预存档案未被触碰）
            detail = client.get(f"/api/v1/financial-analysis/reports/{hist}")
            assert detail.status_code == 200, detail.text[:200]
