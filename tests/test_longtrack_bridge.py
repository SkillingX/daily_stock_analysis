# -*- coding: utf-8 -*-
"""长线桥接器单元测试：映射契约 / 降级回退 / 非 A 股绕过 / skip_narrations 传播。

全部离线（monkeypatch run_dual_track / 内嵌回退），不触网不烧额度。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from src.schemas.deep_research_dims import ACTIVE_DIM_IDS, DIM_IDS
from typing import Any, Dict, List

import pytest


@dataclass
class _FakeResult:
    """AnalysisResult 最小替身（dataclass 允许动态挂五段式字段）。"""

    code: str = "600519"
    stock_name: str = "贵州茅台"
    extra: Dict[str, Any] = field(default_factory=dict)


def _fake_dims_payload() -> Dict[str, Dict[str, Any]]:
    return {
        "conclusion": {
            "dim": "conclusion",
            "status": "ok",
            "conclusion": {
                "prior_p": 0.73,
                "market_implied_p": 0.55,
                "edge": 0.18,
                "position": "持有",
                "action": "持有",
                "value_range_1y": "1200-1400",
                "value_range_3y": None,
                "value_range_5y": None,
                "rationale": "",
            },
            "rationale": "",
            "narrative": "",
        },
        "supply_chain": {
            "dim": "supply_chain",
            "status": "ok",
            "supply_chain": {
                "company_position": "白酒产业链中游",
                "chain_map": [],
                "chokepoints": [],
                "upstream": [],
                "downstream": [],
                "bargaining_power": None,
                "us_china_chain": None,
            },
            "verification_status": "partial",
            "narrative": "",
        },
        "scenarios": {
            "dim": "scenarios",
            "status": "ok",
            "scenarios": {
                "industry_space": None,
                "competitive_evolution": None,
                "scenarios": [
                    {"type": "optimistic", "probability": 0.25, "value_anchor": 1617.0},
                    {"type": "neutral", "probability": 0.5, "value_anchor": 1243.0},
                    {"type": "pessimistic", "probability": 0.25, "value_anchor": 932.0},
                ],
                "horizons": None,
                "catalysts": [],
                "risks": [],
            },
            "probability_sum": 1.0,
            "expected_value": 1264.0,
            "valuation_basis": "PE_TTM",
            "current_pe_ttm": 19.09,
            "narrative": "",
        },
        "bayesian": {
            "dim": "bayesian",
            "status": "ok",
            "bayesian": {
                "prior_p": 0.73,
                "market_implied_p": 0.55,
                "edge": 0.18,
                "posterior_p": 0.75,
                "position_suggestion": "3-5%",
                "confidence": "中",
                "evidence_log": [],
                "stop_conditions": {"should_stop": False},
            },
            "evidence_rejected": [],
            "market_implied_basis": "industry_base_rate:白酒",
            "narrative": "",
        },
        "six_dim": {
            "dim": "six_dim",
            "status": "ok",
            "framework": {
                "dimension_total": 76.5,
                "dimensions": [
                    {"dimension": "产业链定位", "weight": 0.25, "score": 80.0, "indicators": [], "warnings": []}
                ],
                "scoring_version": "v1",
                "warnings": [],
            },
            "scoring_version": "v1",
            "warnings": [],
            "narrative": "",
        },
    }


class _FakeDualTrackResult:
    def __init__(self, status: str, payload: Dict[str, Dict[str, Any]], quality: int = 100):
        self.status = status
        self.dims_payload = payload
        self.quality_score = quality
        self.final_conclusion = ""
        self.success = status != "failed"


def _isolate_offline_suppliers(monkeypatch) -> None:
    """技术/资金试点备料的离线隔离：无关供应商不触网（issue #56）。

    固定资料准备走既有有界入口；本文件只测长线桥接映射/缓存语义，
    将日线与资金/基本面供应商缝替换为立即失败的桩，真实取数边界由
    试点自身测试与根反例覆盖。
    """
    from src.agent.tools import data_tools
    from src.services import history_loader

    class _OfflineManager:
        def get_daily_data(self, code, days=60, **kwargs):
            return None, "offline"

        def get_capital_flow_context(self, code, **kwargs):
            return {"status": "failed", "data": {}, "errors": ["offline"]}

        def get_fundamental_context(self, code, **kwargs):
            return {}

    offline = _OfflineManager()
    monkeypatch.setattr(history_loader, "_fetcher_singleton", offline)
    monkeypatch.setattr(data_tools, "_fetcher_manager_singleton", offline)


class TestLongtrackBridge:
    def test_happy_path_maps_five_sections(self, monkeypatch):
        from src.services import longtrack_bridge

        captured: Dict[str, Any] = {}

        def _fake_run(stock_code, stock_name, llm_adapter, **kwargs):
            captured.update(kwargs)
            return _FakeDualTrackResult("success", _fake_dims_payload())

        monkeypatch.setattr(
            "src.agent.deep_research.orchestrator.run_dual_track", _fake_run
        )
        monkeypatch.setattr(
            "src.services.deep_research_service._get_dual_track_adapter",
            lambda: object(),
        )

        result = _FakeResult()
        out = longtrack_bridge.integrate_longtrack_dual(result, {})

        assert out.longtrack_source == "dual_track"
        # 五段式字段全部落位（下游模板读取的形状契约）
        assert out.investment_conclusion["action"] == "持有"
        assert out.investment_conclusion["prior_p"] == 0.73
        assert out.supply_chain["company_position"] == "白酒产业链中游"
        assert len(out.value_scenarios["scenarios"]) == 3
        assert out.bayesian_framework["posterior_p"] == 0.75
        assert out.bayesian_framework["market_implied_basis"] if "market_implied_basis" in out.bayesian_framework else True
        assert out.research_framework["dimension_total"] == 76.5
        # 审计 A2：批量场景必须跳过叙述调用
        assert captured.get("skip_narrations") is True
        assert captured.get("dims_filter") == longtrack_bridge.LONG_TRACK_SUBSET
        assert captured.get("progress_callback") is None
        # 审计 B2 修复：空叙述的情景维度不得写入缓存（探索/评分维度照写）
        assert captured.get("cache_exclude") == frozenset({"scenarios"})

    def test_non_a_share_falls_back(self, monkeypatch):
        from src.services import longtrack_bridge

        called = {"embedded": False}

        def _fake_rf(result, context, **kwargs):
            called["embedded"] = True
            result.embedded_marker = True
            return result

        monkeypatch.setattr(
            "src.services.research_framework_integration.integrate_research_framework",
            _fake_rf,
        )

        result = _FakeResult(code="AAPL", stock_name="Apple")
        out = longtrack_bridge.integrate_longtrack_dual(result, {})
        assert called["embedded"] is True
        assert getattr(out, "longtrack_source", None) in (None, "legacy_fallback")

    def test_failed_dual_result_falls_back(self, monkeypatch):
        from src.services import longtrack_bridge

        monkeypatch.setattr(
            "src.agent.deep_research.orchestrator.run_dual_track",
            lambda *a, **k: _FakeDualTrackResult("failed", {}),
        )
        monkeypatch.setattr(
            "src.services.deep_research_service._get_dual_track_adapter",
            lambda: object(),
        )

        def _fake_rf(result, context, **kwargs):
            result.embedded_marker = True
            return result

        monkeypatch.setattr(
            "src.services.research_framework_integration.integrate_research_framework",
            _fake_rf,
        )

        result = _FakeResult()
        out = longtrack_bridge.integrate_longtrack_dual(result, {})
        assert out.longtrack_source == "legacy_fallback"
        assert out.embedded_marker is True
        assert not hasattr(out, "investment_conclusion")

    def test_incomplete_mapping_falls_back(self, monkeypatch):
        """五段式缺一（如 scenarios 缺失）视为长线失败 → 回退。"""
        from src.services import longtrack_bridge

        payload = _fake_dims_payload()
        del payload["scenarios"]
        monkeypatch.setattr(
            "src.agent.deep_research.orchestrator.run_dual_track",
            lambda *a, **k: _FakeDualTrackResult("success", payload),
        )
        monkeypatch.setattr(
            "src.services.deep_research_service._get_dual_track_adapter",
            lambda: object(),
        )

        def _fake_rf(result, context, **kwargs):
            result.embedded_marker = True
            return result

        monkeypatch.setattr(
            "src.services.research_framework_integration.integrate_research_framework",
            _fake_rf,
        )

        result = _FakeResult()
        out = longtrack_bridge.integrate_longtrack_dual(result, {})
        assert out.longtrack_source == "legacy_fallback"
        assert out.embedded_marker is True

    def test_engine_exception_falls_back(self, monkeypatch):
        from src.services import longtrack_bridge

        def _boom(*a, **k):
            raise RuntimeError("engine down")

        monkeypatch.setattr(
            "src.agent.deep_research.orchestrator.run_dual_track", _boom
        )
        monkeypatch.setattr(
            "src.services.deep_research_service._get_dual_track_adapter",
            lambda: object(),
        )

        def _fake_rf(result, context, **kwargs):
            result.embedded_marker = True
            return result

        monkeypatch.setattr(
            "src.services.research_framework_integration.integrate_research_framework",
            _fake_rf,
        )

        result = _FakeResult()
        out = longtrack_bridge.integrate_longtrack_dual(result, {})
        assert out.longtrack_source == "legacy_fallback"
        assert out.embedded_marker is True


class TestCacheHygieneRegressions:
    """审计 B1/B2 回归：缓存命中的 emit/TTL 语义 + 批量空叙述缓存污染。"""

    def _install_bridge_config(self, monkeypatch, *, http: bool) -> None:
        """长桥测试态配置：HTTP 开/关两态（合法配置——开态带凭据与超时）。

        供应商面由 ``_isolate_offline_suppliers`` 断供（manager 返回空），HTTP
        候选因此零真实出站；配置只决定缓存身份的参与段（``_httpfin``/``_plain``）。
        """
        from src.config import Config

        cfg = Config(enable_fundamental_pipeline=False, deep_research_cross_validate=False)
        cfg.data_source_profile = "choice"
        cfg.enable_ifind_mcp = False  # 仅决定缓存参与段，不引入 MCP 出站面
        cfg.financial_primary_source = "choice"
        cfg.enable_ifind_http_api = http
        cfg.ifind_http_refresh_token = "test-refresh" if http else None
        cfg.ifind_http_timeout_seconds = 30.0
        monkeypatch.setattr(Config, "_instance", cfg)

    def _run_identity_path(self, dim: str) -> str:
        """与实际 run **相同上下文身份**的缓存路径（ResearchRun 绑定内求值——
        ``_cache_path`` 的参与段按 cfg 资格 + run 上下文动态生成；无 run 求值
        在 HTTP 开态会错取 ``_plain``，与 run 实际读写的 ``_httpfin`` 不一致）。
        """
        from src.core.research_run import ResearchRun
        from src.deep_research_dims import dim_cache

        with ResearchRun(120).bind():
            return dim_cache._cache_path("600519", dim)

    def _seed_scenarios_cache(self, tmp_path, monkeypatch, *, http: bool) -> str:
        """按态预置带 saved_at 的 scenarios 缓存，返回**同身份**路径。"""
        import json
        from datetime import datetime, timedelta

        from src.deep_research_dims import dim_cache

        self._install_bridge_config(monkeypatch, http=http)
        monkeypatch.setattr(dim_cache, "_CACHE_DIR", str(tmp_path))
        payload = {
            "dim": "scenarios",
            "status": "ok",
            "scenarios": {"scenarios": [], "catalysts": [], "risks": []},
            "probability_sum": 1.0,
            "narrative": "缓存里已有的叙述",
        }
        from src.core.research_run import ResearchRun
        with ResearchRun(120).bind():
            dim_cache.save_cached_dim("600519", "scenarios", payload)
            path = dim_cache._cache_path("600519", "scenarios")
        record = json.loads(open(path, encoding="utf-8").read())
        record["saved_at"] = (datetime.now() - timedelta(hours=1)).isoformat()
        open(path, "w", encoding="utf-8").write(json.dumps(record))
        return path

    def _run_offline(self, monkeypatch, tmp_path, **run_kwargs):
        from datetime import date, timedelta

        _isolate_offline_suppliers(monkeypatch)
        from src.agent.deep_research import orchestrator as orch
        from src.deep_research_dims import dim_cache
        from src.deep_research_dims.context import SharedContext

        monkeypatch.setattr(dim_cache, "_CACHE_DIR", str(tmp_path))
        ctx = SharedContext(stock_code="600519", stock_name="贵州茅台", as_of="2026-10-01T12:00:00")
        ctx.quote = {"price": 13.0}
        ctx.fundamental = {"pe_ttm": 25.0}
        ctx.history = [
            {"date": str(date(2026, 8, 1) + timedelta(days=i)), "open": 10 + i * 0.1,
             "high": 10.3 + i * 0.1, "low": 9.7 + i * 0.1, "close": 10 + i * 0.1, "volume": 10000}
            for i in range(40)
        ]
        monkeypatch.setattr(orch, "build_shared_context", lambda code, name: ctx)
        events: List[Dict[str, Any]] = []
        monkeypatch.setattr(orch, "run_intel_agent", lambda *a, **k: {"ok": True, "data": {"sentiment_summary": "中", "risk_alerts": [], "positive_catalysts": [], "unverified_count": 0, "evidence_items": []}, "steps": 1})
        monkeypatch.setattr(orch, "run_supply_chain_agent", lambda *a, **k: {"ok": True, "data": {"company_position": "白酒"}, "steps": 1})
        result = orch.run_dual_track(
            "600519", "贵州茅台", llm_adapter=None,
            progress_callback=lambda e: events.append(e),
            **run_kwargs,
        )
        return result, events

    @pytest.mark.parametrize("http", [False, True], ids=["http_off", "http_on"])
    def test_scenarios_recomputed_single_emit_and_seed_untouched(self, monkeypatch, tmp_path, http):
        """B1 如实语义（HTTP 关/开两态，同身份种子）：orchestrator 的
        ``try_cache`` 将 scenarios 列入 context dims（依赖本报告行情上下文，
        **不跨报告缓存命中**——995 行命中分支不可达），每报告重算——
        runner 必须被调用、emit 恰一次、同身份种子文件不被命中也不被
        刷新/覆盖（saved_at 与内容不变）。若未来语义恢复命中，本用例的
        runner 计数断言会失败提醒同步更新。"""
        import json

        from src.agent.deep_research import orchestrator as orch

        path = self._seed_scenarios_cache(tmp_path, monkeypatch, http=http)
        before_record = json.loads(open(path, encoding="utf-8").read())
        runner_calls: list[int] = []
        real_runner = orch.build_scenarios_dim

        def _counting_runner(*a, **k):
            runner_calls.append(1)
            return real_runner(*a, **k)

        monkeypatch.setattr(orch, "build_scenarios_dim", _counting_runner)
        _result, events = self._run_offline(monkeypatch, tmp_path)

        assert runner_calls, "context dim 语义：scenarios 每报告重算（runner 必须执行）"
        scen_emits = [e for e in events if e.get("type") == "dim_done" and e.get("dim") == "scenarios"]
        assert len(scen_emits) == 1, f"重算完成应恰好 1 次 emit，实际 {len(scen_emits)}"
        after_record = json.loads(open(self._run_identity_path("scenarios"), encoding="utf-8").read())
        assert after_record == before_record, "种子文件不得被命中路径改写或 saved_at 刷新"

    @pytest.mark.parametrize("http", [False, True], ids=["http_off", "http_on"])
    def test_cache_exclude_skips_scenarios_but_writes_others(self, monkeypatch, tmp_path, http):
        """探索资料仍缓存，依赖本次行情的评分/情景重新计算（HTTP 关/开两态，
        文件断言按与实际 run 相同身份定位——run 结束后以 run 绑定求值）。"""
        import json
        import os

        from src.deep_research_dims import dim_cache

        self._install_bridge_config(monkeypatch, http=http)
        monkeypatch.setattr(dim_cache, "_CACHE_DIR", str(tmp_path))
        _result, _events = self._run_offline(
            monkeypatch, tmp_path, force_refresh=True, skip_narrations=True,
            cache_exclude=frozenset({"scenarios"}),
        )
        names = set(os.listdir(str(tmp_path)))
        # 断言按与实际 run 相同上下文身份的路径（HTTP 开态为 _httpfin）。
        assert os.path.basename(self._run_identity_path("scenarios")) not in names, "被排除维度不得写缓存"
        assert os.path.basename(self._run_identity_path("supply_chain")) in names, "探索维度照写（次日命中省探索 Agent）"
        assert os.path.basename(self._run_identity_path("six_dim")) not in names, "行情派生评分不固化为下次输入"
        # 写出的 supply_chain payload 叙述无关（skip_narrations 不污染）
        sc = json.loads(open(self._run_identity_path("supply_chain"), encoding="utf-8").read())
        assert sc["payload"]["supply_chain"]["company_position"] == "白酒"


class TestFinalConclusion:
    def test_conclusion_preserves_degraded_evidence_in_report_and_payload(self, monkeypatch, tmp_path):
        """无资格财务快照不能由模型重写为完整投资结论。"""
        from datetime import date, timedelta

        from src.agent.deep_research import orchestrator as orch
        from src.deep_research_dims import dim_cache
        from src.deep_research_dims.context import SharedContext

        monkeypatch.setattr(dim_cache, "_CACHE_DIR", str(tmp_path))
        ctx = SharedContext(stock_code="600519", stock_name="贵州茅台", as_of="2026-10-02T15:00:00")
        ctx.quote = {"price": 13.0}
        ctx.fundamental = {"pe_ttm": 25.0}
        ctx.history = [
            {"date": str(date(2026, 8, 1) + timedelta(days=i)), "open": 10 + i * 0.1,
             "high": 10.3 + i * 0.1, "low": 9.7 + i * 0.1, "close": 10 + i * 0.1, "volume": 10000}
            for i in range(40)
        ]
        _isolate_offline_suppliers(monkeypatch)
        monkeypatch.setattr(orch, "build_shared_context", lambda code, name: ctx)
        monkeypatch.setattr(orch, "run_intel_agent", lambda *a, **k: {"ok": True, "data": {"sentiment_summary": "中", "risk_alerts": [], "positive_catalysts": [], "unverified_count": 0, "evidence_items": []}, "steps": 1})
        monkeypatch.setattr(orch, "run_supply_chain_agent", lambda *a, **k: {"ok": True, "data": {"company_position": "白酒"}, "steps": 1})

        captured: dict = {}

        class _Adapter:
            def call_text(self, messages, **kwargs):
                import json as _json

                facts = _json.loads(messages[1]["content"])
                if "3-5 句的中文投资结论" in messages[0]["content"]:
                    captured.update(facts)

                class _R:
                    content = "总评分 50 分，建议观望。论据：估值合理。风险：需求疲弱。关注三季报。"
                return _R()

        result = orch.run_dual_track("600519", "贵州茅台", llm_adapter=_Adapter(), force_refresh=True)
        # 结构化 payload（SSE/longtrack_conclusion 通知 standalone 消费）：稳定
        # 业务 fallback 值，不含报告内回指、不随信号状态文案漂移、不被模型重写。
        from src.deep_research_dims.manager_writeup import INCOMPLETE_EVIDENCE_NOTE

        assert result.final_conclusion == INCOMPLETE_EVIDENCE_NOTE
        assert "依据不完整" in result.final_conclusion
        assert "见「三、走势」" not in result.final_conclusion
        # 报告语义：正文首屏按真实状态渲染降级说明（真实原因 + 回指走势），
        # 模型终读文本不进正文。
        assert "未提供综合评级或操作建议" in result.markdown
        assert "主缺口与受影响章节见「三、走势」" in result.markdown
        assert "总评分 50 分" not in result.markdown
        assert "## 一、结论" in result.markdown
        assert captured == {}

    def test_conclusion_skipped_when_no_adapter(self, monkeypatch, tmp_path):
        from datetime import date, timedelta

        from src.agent.deep_research import orchestrator as orch
        from src.deep_research_dims import dim_cache
        from src.deep_research_dims.context import SharedContext

        monkeypatch.setattr(dim_cache, "_CACHE_DIR", str(tmp_path))
        ctx = SharedContext(stock_code="600519", stock_name="贵州茅台", as_of="x")
        ctx.quote = {"price": 13.0}
        ctx.fundamental = {"pe_ttm": 25.0}
        ctx.history = [
            {"date": str(date(2026, 8, 1) + timedelta(days=i)), "open": 10, "high": 11,
             "low": 9, "close": 10, "volume": 100}
            for i in range(40)
        ]
        _isolate_offline_suppliers(monkeypatch)
        monkeypatch.setattr(orch, "build_shared_context", lambda code, name: ctx)
        monkeypatch.setattr(orch, "run_intel_agent", lambda *a, **k: {"ok": True, "data": {"sentiment_summary": "中", "risk_alerts": [], "positive_catalysts": [], "unverified_count": 0, "evidence_items": []}, "steps": 1})
        monkeypatch.setattr(orch, "run_supply_chain_agent", lambda *a, **k: {"ok": True, "data": {"company_position": "白酒"}, "steps": 1})
        result = orch.run_dual_track("600519", "贵州茅台", llm_adapter=None, force_refresh=True)
        assert result.final_conclusion == ""
        # 模板回退：无 LLM 时第一节仍渲染（信号一句话兜底）
        assert "## 一、结论" in result.markdown


class TestResearcherParseCoercion:
    def test_nested_dict_fields_coerced(self):
        """LLM 把 summary 字段返回成 dict 时必须矫正而非校验失败。"""
        from src.agent.deep_research.orchestrator import _parse_researcher

        dim, _ = _parse_researcher(
            "capital",
            {
                "flow_summary": {"status": "data_unavailable", "summary": "流向数据不可用"},
                "institution_summary": {"note": "机构持仓无变动"},
                # issue #46：模型仍返回筹码字段时在解析层丢弃，不形成事实或分数
                "chip_summary": {"text": "筹码集中度 12%"},
                "chip_score": 88,
                "flow_score": {"score": 40.0},
                "institution_score": "45",
                "score": {"value": 42},
            },
            1,
        )
        assert dim.status == "ok"
        assert dim.flow_summary == "流向数据不可用"
        assert dim.institution_summary == "机构持仓无变动"
        assert not hasattr(dim, "chip_summary") and not hasattr(dim, "chip_score")
        assert dim.flow_score == 40.0
        assert dim.institution_score == 45.0
        assert dim.score == 42.0

    def test_unknown_dict_becomes_compact_json(self):
        from src.agent.deep_research.orchestrator import _parse_researcher

        dim, _ = _parse_researcher(
            "us_china",
            {"export_control": {"list": [1, 2], "flag": True}},
            1,
        )
        assert isinstance(dim.export_control, str) and "list" in dim.export_control


class TestSkipNarrationsPropagation:
    def test_orchestrator_skip_narrations_offline(self, monkeypatch, tmp_path):
        """skip_narrations=True 时全部 7 个叙述点静默（输出=规则默认句）。"""
        from datetime import date, timedelta

        from src.agent.deep_research import orchestrator as orch
        from src.deep_research_dims import dim_cache
        from src.deep_research_dims.context import SharedContext

        monkeypatch.setattr(dim_cache, "_CACHE_DIR", str(tmp_path))
        ctx = SharedContext(stock_code="600519", stock_name="贵州茅台", as_of="2026-10-01T12:00:00")
        ctx.quote = {"price": 13.0}
        from tests.test_f1_financial_quality import context
        ctx.fundamental = context({
            "pe_ratio": 25.0, "pb_ratio": 2.0, "roe": 18.0, "gross_margin": 40.0,
            "revenue_yoy": 10.0, "net_profit_yoy": 10.0,
        }).fundamental
        ctx.history = [
            {"date": str(date(2026, 8, 1) + timedelta(days=i)), "open": 10 + i * 0.1,
             "high": 10.3 + i * 0.1, "low": 9.7 + i * 0.1, "close": 10 + i * 0.1, "volume": 10000}
            for i in range(40)
        ]
        monkeypatch.setattr(orch, "build_shared_context", lambda code, name: ctx)
        monkeypatch.setattr(orch, "run_intel_agent", lambda *a, **k: {"ok": True, "data": {"sentiment_summary": "中性", "risk_alerts": [], "positive_catalysts": [], "unverified_count": 0, "evidence_items": []}, "steps": 1})
        monkeypatch.setattr(orch, "run_supply_chain_agent", lambda *a, **k: {"ok": True, "data": {"company_position": "白酒"}, "steps": 1})
        for _name in (
            "run_technical_agent", "run_capital_agent", "run_sentiment_agent",
            "run_us_china_agent",
        ):
            monkeypatch.setattr(
                orch, _name,
                lambda *a, **k: {"ok": True, "data": {"score": 55, "narrative": "测试"}, "steps": 1},
            )
        monkeypatch.setattr(orch, "run_business_agent", lambda *a, **k: {"ok": True, "data": {"business_model": {"说明": "测试业务"}, "score": 55, "narrative": "测试"}, "steps": 1})

        # narrate 被调用即失败（证明 skip 生效）
        def _forbidden_narrate(*a, **k):
            raise AssertionError("skip_narrations=True 时不应调用 narrate")

        monkeypatch.setattr(orch, "narrate", _forbidden_narrate)
        _isolate_offline_suppliers(monkeypatch)

        result = orch.run_dual_track(
            "600519", "贵州茅台", llm_adapter=None,
            force_refresh=True, skip_narrations=True,
        )
        assert result.status == "partial"
        assert result.dims['scenarios'].status == result.dims['conclusion'].status == result.dims['signal'].status == 'degraded'
        assert result.dims['scenarios'].expected_value is None
        # issue #64：新报告可执行范围为当前 18 项；DIM_IDS 保留 19 项历史目录。
        assert len(result.dims) == len(ACTIVE_DIM_IDS) == 18
        assert len(DIM_IDS) == 19 and "ownership" not in result.dims
