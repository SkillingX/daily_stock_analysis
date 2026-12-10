# -*- coding: utf-8 -*-
"""issue #124：完整双轨深研关联基本面专项报告（审查收敛后）。

覆盖已确认 seam：
1. 专项准入唯一判定 ``orchestrator._fund_specialty_admitted``（生产入口，
   覆盖 no report_id 全量/基准脚本、长线批量桥接 ``LONG_TRACK_SUBSET``、
   report_id 维度子集/全量）；
2. ``fundamentals_service.ensure_specialty_for_deep_research``（活跃深研
   上下文内的独立身份隔离、预算收尾余量、父上下文恢复、开始门）；
3. 独立生成同日复用（资格 + 可读正文单处谓词；单条损坏不中止遍历）；
4. 存档 ID（uuid4 纯数字后缀：同微秒跨秒删/建仍新 ID，白名单兼容）；
5. 渲染层（business 分节专项链接行 + 待移动标记派生主文/完整文）；
6. 深研 PDF 专项链接改写（可信配置/降级/畸形 host 异常）。

基本面 id 沿详情白名单 ``^fd_\\d{12}(_\\d+)?$``。
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict

import pytest


# ---------------------------------------------------------------------------
# 测试工具
# ---------------------------------------------------------------------------

def _payload(status: str = "ok", **extra: Any) -> Dict[str, Any]:
    base: Dict[str, Any] = {"dim": "x", "status": status, "narrative": f"{status} 叙述", "data_gaps": []}
    if status == "degraded":
        base["degraded_reason"] = "测试降级"
    base.update(extra)
    return base


def get_db():
    from src.storage import get_db as _get_db

    return _get_db()


def _archive_specialty(
    report_id: str, code: str = "600519", name: str = "贵州茅台",
    dims_extra: Dict[str, Any] | None = None,
) -> Dict[str, Any]:
    """直接存档一份专项（记录 + 可读正文），返回记录。"""
    import src.services.fundamentals_service as svc

    svc._REPORT_DIR.mkdir(parents=True, exist_ok=True)
    md_path = svc._REPORT_DIR / f"{report_id}.md"
    md_path.write_text(f"# {name} 基本面专项正文\n", encoding="utf-8")
    dims: Dict[str, Any] = {
        "business": _payload("ok", dim="business"),
        "sector": _payload("ok", dim="sector"),
        "financial": _payload("ok", dim="fundamental"),
        "_data_contract": "test-contract",
    }
    if dims_extra:
        dims.update(dims_extra)
    record = {
        "id": report_id, "stock_code": code, "stock_name": name,
        "md_path": str(md_path),
        "dims_json": json.dumps(dims, ensure_ascii=False),
        "created_at": datetime.now(),
    }
    assert get_db().save_fundamentals_report(record)
    return record


@pytest.fixture
def fundamentals_env(monkeypatch, tmp_path):
    """隔离专项产物目录、冻结契约值，并清理同股历史残留。"""
    import src.config as config_mod
    import src.services.fundamentals_service as svc

    monkeypatch.setattr(svc, "_REPORT_DIR", tmp_path / "fundamentals")
    monkeypatch.setattr(
        type(config_mod.get_config()), "financial_cache_contract",
        property(lambda self: "test-contract"),
    )
    for code in ("600519", "300260"):
        rows, _ = get_db().list_fundamentals_reports(code, limit=200, offset=0)
        for r in rows:
            get_db().delete_fundamentals_report(r["id"])
    yield svc
    for code in ("600519", "300260"):
        rows, _ = get_db().list_fundamentals_reports(code, limit=200, offset=0)
        for r in rows:
            get_db().delete_fundamentals_report(r["id"])


# ---------------------------------------------------------------------------
# Seam 1：专项准入唯一判定（生产入口）
# ---------------------------------------------------------------------------

class TestFundSpecialtyAdmission:
    """``_fund_specialty_admitted``：只在正常保存的完整双轨报告上下文进专项。"""

    def _admitted(self, report_id: Any, dims_filter: Any) -> bool:
        from src.agent.deep_research.orchestrator import _fund_specialty_admitted

        return _fund_specialty_admitted(report_id, dims_filter)

    def test_full_request_with_report_id_admitted(self):
        from src.schemas.deep_research_dims import ACTIVE_DIM_IDS

        assert self._admitted("600519_202612091200", None) is True
        assert self._admitted("600519_202612091200", set()) is True
        assert self._admitted("600519_202612091200", set(ACTIVE_DIM_IDS)) is True

    def test_no_report_id_full_request_not_admitted(self):
        """基准脚本/批量桥接等无 report_id 的全量调用不进专项。"""
        assert self._admitted(None, None) is False
        assert self._admitted(None, set()) is False

    def test_longtrack_subset_without_report_id_not_admitted(self):
        """自选/日常长线：LONG_TRACK_SUBSET 恰好等于全集且无 report_id → 不进。"""
        from src.services.longtrack_bridge import LONG_TRACK_SUBSET
        from src.schemas.deep_research_dims import ACTIVE_DIM_IDS

        assert set(LONG_TRACK_SUBSET) == set(ACTIVE_DIM_IDS)  # 陷阱前提
        assert self._admitted(None, set(LONG_TRACK_SUBSET)) is False

    def test_subset_with_report_id_not_admitted(self):
        """快速版/维度子集（即使有 report_id）不进专项。"""
        assert self._admitted("600519_202612091200", {"business"}) is False

    def test_empty_report_id_not_admitted(self):
        assert self._admitted("", None) is False


# ---------------------------------------------------------------------------
# Seam 2：ensure 的独立身份隔离与预算收尾余量
# ---------------------------------------------------------------------------

class TestEnsureSpecialtyIsolation:
    def _make_run(self, timeout: float = 600.0):
        from src.core.research_run import ResearchRun

        return ResearchRun(timeout)

    def test_specialty_runs_with_independent_context_and_restores_parent(
        self, fundamentals_env, monkeypatch, tmp_path
    ):
        """活跃深研上下文内：专项内 current_research 清空（独立 provider scope），
        深研身份谓词为 False，父截止减收尾余量进 request_deadline，离开后父
        上下文恢复。"""
        from src.core.research_run import current_research
        from src.patches.eastmoney_patch import request_deadline
        from src.services import fundamentals_service as svc

        run = self._make_run(200.0)  # 170s（父截止-收尾）< 专项自身 300s → min 走父截止
        observed: Dict[str, Any] = {}
        from time import monotonic as _monotonic

        outer_deadline = _monotonic() + 10_000.0  # 远期外层 deadline，验证被显式覆盖

        def _spy_generate(code, name, force_refresh=False, check=None):
            from data_provider.base import ifind_deep_research_scope_active
            from data_provider.ifind_http_daily_adapter import http_financial_participation_active

            observed["ctx"] = current_research.get()
            observed["ifind_scope"] = ifind_deep_research_scope_active(False)
            observed["http_participation"] = http_financial_participation_active()
            observed["deadline"] = request_deadline.get()
            return {"report_id": "fd_202612090900_7", "status": "success"}

        monkeypatch.setattr(svc, "generate_fundamentals_report", _spy_generate)
        # 桩 generate 不真实写档：链接查询按新契约（无记录不给链接）需命中记录，
        # 且链接前正文复核要求真实可读路径（tmp_path 预置可读正文）。
        body_path = tmp_path / "fd_202612090900_7.md"
        body_path.write_text("# 基本面正文\n", encoding="utf-8")

        def _lookup_report(rid):
            if rid != "fd_202612090900_7":
                return None
            return {"created_at": "2026-12-09T09:00:00", "md_path": str(body_path)}

        monkeypatch.setattr(get_db(), "get_fundamentals_report", _lookup_report)
        with run.bind():
            outer_token = request_deadline.set(outer_deadline)
            try:
                out = svc.ensure_specialty_for_deep_research("600519", "贵州茅台", run=run)
            finally:
                request_deadline.reset(outer_token)
            assert current_research.get() is run  # 父上下文恢复
        assert out["status"] == "generated"
        assert out["report_id"] == "fd_202612090900_7"
        assert observed["ctx"] is None  # 专项内独立身份（非深研 scope）
        assert observed["ifind_scope"] is False
        assert observed["http_participation"] is False
        from src.core.research_run import SPECIALTY_CLOSING_RESERVE_SECONDS

        assert observed["deadline"] == pytest.approx(run.deadline - SPECIALTY_CLOSING_RESERVE_SECONDS)
        assert observed["deadline"] < outer_deadline

    def test_remaining_budget_below_reserve_does_not_start(self, fundamentals_env):
        """剩余预算不足收尾余量 → 不启动专项，主研保留收尾。"""
        from src.services import fundamentals_service as svc

        run = self._make_run(1.0)  # remaining ≈ 1s < 30s 余量
        out = svc.ensure_specialty_for_deep_research("600519", "贵州茅台", run=run)
        assert out["status"] == "not_generated"
        assert "收尾" in out["reason"]

    def test_stopped_run_raises_at_start(self, fundamentals_env):
        """run 已取消 → 开始门 ResearchStopped（不吞，冻结路径接管）。"""
        import pytest as _pytest

        from src.core.research_run import ResearchStopped
        from src.services import fundamentals_service as svc

        run = self._make_run(600.0)
        run.stop("cancelled")
        with _pytest.raises(ResearchStopped):
            svc.ensure_specialty_for_deep_research("600519", "贵州茅台", run=run)

    def test_non_a_share_code_not_generated(self, fundamentals_env):
        from src.services import fundamentals_service as svc

        out = svc.ensure_specialty_for_deep_research("AAPL", "Apple")
        assert out["status"] == "not_generated"

    def test_parent_cancelled_at_snapshot_return_stops_model_dispatch(
        self, fundamentals_env, monkeypatch
    ):
        """快照返回时父已取消 → 不派发 business 模型、不写档（可重放）。"""
        import pytest as _pytest

        from src.core.research_run import ResearchStopped
        from src.services import fundamentals_service as svc

        run = self._make_run(600.0)
        ctx = SimpleNamespace(fundamental={}, quote={}, stock_name="样本")
        dispatched: list = []

        def _ctx(*args: Any, **kwargs: Any):
            run.stop("cancelled")  # 共享快照取数期间用户取消
            return ctx

        monkeypatch.setattr("src.deep_research_dims.context.build_shared_context", _ctx)
        monkeypatch.setattr(svc, "_research_dim",
                            lambda *a, **k: dispatched.append(a) or _payload("ok", dim="business"))
        with _pytest.raises(ResearchStopped):
            svc.ensure_specialty_for_deep_research("600519", "贵州茅台", run=run)
        assert dispatched == []  # 无后续模型派发
        rows, _ = get_db().list_fundamentals_reports("600519", limit=50, offset=0)
        assert rows == []  # 已取消轮次不落任何专项产物

    def test_parent_cancelled_after_research_skips_archive_write(
        self, fundamentals_env, monkeypatch
    ):
        """研究完成后、写档前父已取消 → 不写档（ResearchStopped 上抛）。"""
        import pytest as _pytest

        from src.core.research_run import ResearchStopped
        from src.services import fundamentals_service as svc

        run = self._make_run(600.0)
        ctx = SimpleNamespace(fundamental={}, quote={}, stock_name="样本")
        monkeypatch.setattr("src.deep_research_dims.context.build_shared_context",
                            lambda *a, **k: ctx)
        monkeypatch.setattr(svc, "_research_dim",
                            lambda *a, **k: _payload("ok", dim="business"))

        def _rule(dim_id, code, name, ctx_arg, position_text=""):
            run.stop("cancelled")  # 研究返回后、写档前取消
            return _payload("ok", dim=dim_id)

        monkeypatch.setattr(svc, "_rule_dim", _rule)
        with _pytest.raises(ResearchStopped):
            svc.ensure_specialty_for_deep_research("600519", "贵州茅台", run=run)
        rows, _ = get_db().list_fundamentals_reports("600519", limit=50, offset=0)
        assert rows == []  # 不写档


# ---------------------------------------------------------------------------
# Seam 3：独立生成同日复用（资格 + 可读正文，单处谓词）
# ---------------------------------------------------------------------------

    def test_link_rejected_when_body_vanished_before_lookup(
        self, fundamentals_env, monkeypatch, tmp_path
    ):
        """存档后正文被删（仅剩 DB 行）→ 链接前正文复核拒绝关联（与财务/
        板块同一末端契约）。"""
        from src.core.research_run import ResearchRun
        from src.services import fundamentals_service as svc

        run = self._make_run(60.0)
        body_path = tmp_path / "fd_vanished.md"
        body_path.write_text("# 正文\n", encoding="utf-8")

        monkeypatch.setattr(
            svc, "generate_fundamentals_report",
            lambda *a, **k: {"report_id": "fd_vanished", "status": "success"},
        )
        monkeypatch.setattr(
            get_db(), "get_fundamentals_report",
            lambda rid: {"created_at": "2026-12-09T09:00:00", "md_path": str(body_path)}
            if rid == "fd_vanished" else None,
        )
        body_path.unlink()  # 存档后正文删除（仅剩 DB 行）
        out = svc.ensure_specialty_for_deep_research("600519", "贵州茅台", run=run)
        assert out["status"] == "not_generated"
        assert "正文不可读" in out["reason"]

    def test_link_rejected_when_tail_passes_own_deadline(
        self, fundamentals_env, monkeypatch, tmp_path
    ):
        """二次查库/读取尾段越过基本面自身截止（仍早于父截止）→ 晚到档
        不进本轮（与财务/板块同一末端契约）。"""
        import time as _time

        from src.core.research_run import ResearchRun
        from src.services import fundamentals_service as svc

        run = self._make_run(31.0)  # deadline = 进入 + 1s（收尾余量后窗口 1s）
        body_path = tmp_path / "fd_late.md"
        body_path.write_text("# 正文\n", encoding="utf-8")

        monkeypatch.setattr(
            svc, "generate_fundamentals_report",
            lambda *a, **k: {"report_id": "fd_late", "status": "success"},
        )
        monkeypatch.setattr(
            get_db(), "get_fundamentals_report",
            lambda rid: {"created_at": "2026-12-09T09:00:00", "md_path": str(body_path)}
            if rid == "fd_late" else None,
        )
        real_read = svc.read_report_body

        def _slow_read(record):
            _time.sleep(1.2)  # 尾段越过 1s 自身窗口
            return real_read(record)

        monkeypatch.setattr(svc, "read_report_body", _slow_read)
        out = svc.ensure_specialty_for_deep_research("600519", "贵州茅台", run=run)
        assert out["status"] == "not_generated"
        assert "基本面专项预算超时" in out["reason"]


class TestSameDayReuse:
    def _stub_generation(self, monkeypatch, svc):
        ctx = SimpleNamespace(fundamental={}, quote={}, stock_name="样本")
        monkeypatch.setattr("src.deep_research_dims.context.build_shared_context",
                            lambda *a, **k: ctx)
        monkeypatch.setattr(svc, "_research_dim", lambda *a, **k: _payload("ok", dim="business"))
        monkeypatch.setattr(svc, "_rule_dim",
                            lambda dim_id, code, name, ctx, position_text="": _payload("ok", dim=dim_id))

    def test_reusable_record_returns_already_exists(self, fundamentals_env, monkeypatch):
        """同日合格且正文可读 → already_exists 指向已有版本（零新存档）。"""
        svc = fundamentals_env
        existing = _archive_specialty("fd_202612090900")
        self._stub_generation(monkeypatch, svc)
        out = svc.generate_fundamentals_report("600519", "贵州茅台")
        assert out["status"] == "already_exists"
        assert out["report_id"] == existing["id"]

    def test_record_without_file_is_not_reused(self, fundamentals_env, monkeypatch):
        """仅剩记录（文件缺失）→ 不复用，生成新版本。"""
        svc = fundamentals_env
        orphan = _archive_specialty("fd_202612090901")
        Path(orphan["md_path"]).unlink()
        self._stub_generation(monkeypatch, svc)
        out = svc.generate_fundamentals_report("600519", "贵州茅台")
        assert out["status"] not in ("already_exists",)
        assert out["report_id"] != orphan["id"]

    def test_blank_body_is_not_reused(self, fundamentals_env, monkeypatch):
        """零字节正文 → 不复用。"""
        svc = fundamentals_env
        empty = _archive_specialty("fd_202612090902")
        Path(empty["md_path"]).write_text("", encoding="utf-8")
        self._stub_generation(monkeypatch, svc)
        out = svc.generate_fundamentals_report("600519", "贵州茅台")
        assert out["report_id"] != empty["id"]

    def test_contract_mismatched_candidate_not_reused(self, fundamentals_env, monkeypatch):
        """契约不匹配的当日候选不复用。"""
        svc = fundamentals_env
        stale = _archive_specialty("fd_202612090903", dims_extra={"_data_contract": "other-contract"})
        self._stub_generation(monkeypatch, svc)
        out = svc.generate_fundamentals_report("600519", "贵州茅台")
        assert out["report_id"] != stale["id"]

    def test_corrupt_candidate_does_not_abort_scan(self, fundamentals_env, monkeypatch):
        """单条 dims_json 非 object/损坏只跳过该条，后续合格候选仍命中。"""
        svc = fundamentals_env
        broken = _archive_specialty("fd_202612090904", dims_extra={"_junk_keep": None})
        get_db().save_fundamentals_report({**broken, "dims_json": "[1, 2]"})
        good = _archive_specialty("fd_202612090905")
        self._stub_generation(monkeypatch, svc)
        out = svc.generate_fundamentals_report("600519", "贵州茅台")
        assert out["report_id"] == good["id"]  # 首条损坏未中止，第二条命中

    def test_read_report_body_error_contract(self, fundamentals_env, monkeypatch):
        """缺失/空白 → ReportBodyMissing（404 口径）；权限/解码按读取异常抛出。"""
        import src.services.fundamentals_service as svc

        missing = {"md_path": str(fundamentals_env._REPORT_DIR / "nope.md")}
        with pytest.raises(svc.ReportBodyMissing):
            svc.read_report_body(missing)
        blank = fundamentals_env._REPORT_DIR / "blank.md"
        blank.parent.mkdir(parents=True, exist_ok=True)
        blank.write_text("  \n", encoding="utf-8")
        with pytest.raises(svc.ReportBodyMissing):
            svc.read_report_body({"md_path": str(blank)})
        binary = fundamentals_env._REPORT_DIR / "bin.md"
        binary.write_bytes(b"\xff\xfe\x00broken-utf8")
        with pytest.raises(UnicodeDecodeError):
            svc.read_report_body({"md_path": str(binary)})


# ---------------------------------------------------------------------------
# Seam 4：存档 ID（uuid4 纯数字后缀）
# ---------------------------------------------------------------------------

class TestArchiveIdentity:
    def _dims(self, svc) -> Dict[str, Any]:
        return {
            "business": _payload("ok", dim="business"),
            "sector": _payload("ok", dim="sector"),
            "financial": _payload("ok", dim="fundamental"),
            "_data_contract": "test-contract",
        }

    def test_same_microseconds_across_seconds_get_distinct_ids(self, fundamentals_env):
        """审查复现：12:34:01.123456 存档、删、12:34:02.123456 重建 → 全新 ID。"""
        import re

        svc = fundamentals_env
        dims = self._dims(svc)
        rid_a, _ = svc._write_fundamentals_archive("600519", "贵州茅台", dict(dims), datetime(2026, 12, 9, 12, 34, 1, 123456))
        assert rid_a
        assert get_db().delete_fundamentals_report(rid_a)
        (svc._REPORT_DIR / f"{rid_a}.md").unlink()
        rid_b, _ = svc._write_fundamentals_archive("600519", "贵州茅台", dict(dims), datetime(2026, 12, 9, 12, 34, 2, 123456))
        assert rid_b and rid_b != rid_a  # 微秒分量相同跨秒也不再复用旧 ID
        assert re.fullmatch(r"fd_\d{12}(_\d+)?", rid_b)  # 旧固定链接白名单兼容

    def test_concurrent_archives_claim_distinct_ids(self, fundamentals_env):
        """同一时刻并发存档各自原子独占一个 ID/文件。"""
        svc = fundamentals_env
        dims = self._dims(svc)
        created_at = datetime(2026, 12, 9, 9, 0, 0)
        rid_a, _md_a = svc._write_fundamentals_archive("600519", "贵州茅台", dict(dims), created_at)
        rid_b, _md_b = svc._write_fundamentals_archive("600519", "贵州茅台", dict(dims), created_at)
        assert rid_a and rid_b and rid_a != rid_b
        assert (svc._REPORT_DIR / f"{rid_a}.md").exists()
        assert (svc._REPORT_DIR / f"{rid_b}.md").exists()

    def test_db_occupied_id_is_skipped_during_allocation(self, fundamentals_env):
        """只占 DB 行（正文丢失）的存量 ID 不被分配复用。"""
        import re

        svc = fundamentals_env
        dims = self._dims(svc)
        created_at = datetime(2026, 12, 9, 9, 0, 0)
        rid_a, _ = svc._write_fundamentals_archive("600519", "贵州茅台", dict(dims), created_at)
        (svc._REPORT_DIR / f"{rid_a}.md").unlink()  # 只丢文件，DB 行仍在
        rid_b, _ = svc._write_fundamentals_archive("600519", "贵州茅台", dict(dims), created_at)
        assert rid_b and rid_b != rid_a
        assert get_db().get_fundamentals_report(rid_a) is not None  # 存量记录不受扰
        assert re.fullmatch(r"fd_\d{12}(_\d+)?", rid_b)

    def test_failed_archive_does_not_delete_sibling(self, fundamentals_env, monkeypatch):
        """存档失败只清理本请求独占的文件，不误删对方正文。"""
        svc = fundamentals_env
        dims = self._dims(svc)
        created_at = datetime(2026, 12, 9, 9, 0, 0)
        rid_a, _md_a = svc._write_fundamentals_archive("600519", "贵州茅台", dict(dims), created_at)
        assert rid_a
        sibling_md = (svc._REPORT_DIR / f"{rid_a}.md").read_text(encoding="utf-8")
        monkeypatch.setattr(get_db(), "save_fundamentals_report", lambda record: False)
        rid_b, _md_b = svc._write_fundamentals_archive("600519", "贵州茅台", dict(dims), created_at)
        assert rid_b is None
        assert (svc._REPORT_DIR / f"{rid_a}.md").read_text(encoding="utf-8") == sibling_md


# ---------------------------------------------------------------------------
# Seam 5：渲染层（专项链接行 + 待移动标记派生主文/完整文）
# ---------------------------------------------------------------------------

def _render_view(fund_specialty: Any, business_status: str = "ok") -> str:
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
        "fundamental": dim("fundamental", data_gaps=["测试缺口"]),
        "business": dim("business", status=business_status,
                        business_model={"经营模式": "测试模式"}, main_products={"产品": "测试产品"},
                        competitive_position={"行业地位": "行业前列"}),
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
    )
    return render_markdown(view)


class TestDeepResearchRenderSpecialtyLink:
    def test_business_section_renders_specialty_link(self):
        """已关联 → business 分节渲染固定版本链接（/fundamentals?report=fd_xxx）。"""
        md = _render_view({"status": "generated", "report_id": "fd_202612090900",
                           "created_at": "2026-12-09T09:00:00"})
        assert "(/fundamentals?report=fd_202612090900)" in md
        assert "基本面专项报告" in md

    def test_business_section_renders_not_generated(self):
        """未存档 → 显示「未生成」与原因。"""
        md = _render_view({"status": "not_generated", "reason": "本轮业务画像与基本面研究均未完成"})
        assert "未生成" in md
        assert "本轮业务画像与基本面研究均未完成" in md
        assert "/fundamentals?report=" not in md

    def test_without_specialty_no_line(self):
        """历史报告/未启用联动 → 不渲染专项行。"""
        md = _render_view(None)
        assert "基本面专项报告" not in md
        assert "/fundamentals?report=" not in md

    def test_f1_verification_content_stays_in_main_report(self):
        """F1 财务正文随现在的深研交付（#125 范围），本票不拆。"""
        md = _render_view(None)
        fundamental_section = md.split("<!-- dim:fundamental -->", 1)[1].split("<!-- dim:", 1)[0]
        assert "测试缺口" in fundamental_section

    def test_sector_line_stays_in_main_report(self):
        """F2 板块正文随现在的深研交付（#125 范围），本票不拆。"""
        md = _render_view(None)
        assert "板块：" in md  # F1 分节内板块行保留


class TestMovableProfileSplit:
    """可见拆分：同一 Markdown 派生发布主文（去重）与完整文（子报告事实源）。"""

    def _linked_render(self) -> str:
        return _render_view({"status": "generated", "report_id": "fd_202612090900",
                             "created_at": "2026-12-09T09:00:00"}, business_status="ok")

    def test_markers_present_only_when_linked_and_ok(self):
        assert "<!-- dsa-mv:begin -->" in self._linked_render()
        # 未关联或维度降级：无标记（明细保留在主报告）
        assert "<!-- dsa-mv:begin -->" not in _render_view(None)
        assert ("<!-- dsa-mv:begin -->"
                not in _render_view({"status": "generated", "report_id": "fd_202612090900"},
                                    business_status="degraded"))

    def test_main_drops_details_full_keeps_them(self):
        """发布主文少重复详文；完整文（维度子报告事实源）保留全部明细。"""
        from src.deep_research_dims.render import split_movable_business_profile

        rendered = self._linked_render()
        main, full = split_movable_business_profile(rendered)
        assert "测试模式" not in main  # 经营模式详情拆出
        assert "测试产品" not in main  # 主营产品详情拆出
        assert "叙述" in main  # 关键判断（narrative）保留
        assert "/fundamentals?report=fd_202612090900" in main  # 专项链接保留
        assert "测试模式" in full and "测试产品" in full  # 明细可从子报告定位
        assert "<!-- dsa-movable" not in full and "<!-- dsa-movable" not in main

    def test_financial_and_sector_complete_in_both(self):
        """财务/板块正文不受拆分影响（#125 范围）。"""
        from src.deep_research_dims.render import split_movable_business_profile

        main, full = split_movable_business_profile(self._linked_render())
        for text in (main, full):
            assert "测试缺口" in text.split("<!-- dim:fundamental -->", 1)[1].split("<!-- dim:", 1)[0]
            assert "板块：" in text

    def test_unmarked_render_is_identity(self):
        from src.deep_research_dims.render import split_movable_business_profile

        plain = _render_view(None)
        main, full = split_movable_business_profile(plain)
        assert main == plain and full == plain  # 历史/未关联渲染两份等同

    def test_dim_subreport_derived_from_full_keeps_details(self):
        """维度子报告从完整文切分：business 子报告仍含被拆出的明细。"""
        from src.deep_research_dims.render import split_dim_sections, split_movable_business_profile

        _main, full = split_movable_business_profile(self._linked_render())
        business_section = split_dim_sections(full)["business"]
        assert "测试模式" in business_section
        assert "测试产品" in business_section


# ---------------------------------------------------------------------------
# Seam 6：深研 PDF 专项链接（可信配置/降级/畸形 host）
# ---------------------------------------------------------------------------

class TestPdfSpecialtyLinks:
    def _resolve(self, monkeypatch, base_url: str) -> Any:
        # config 读取分工在入口（_effective_site_base）：resolver base 必传可空
        from src.services.deep_research_service import (
            _effective_site_base,
            _resolve_specialty_pdf_links,
        )

        monkeypatch.setattr("src.services.deep_research_service.get_config",
                            lambda: SimpleNamespace(report_public_base_url=base_url))
        return lambda md: _resolve_specialty_pdf_links(md, _effective_site_base())

    _MD = "📊 [fd_202612090900 查看正文](/fundamentals?report=fd_202612090900)"

    def test_rewrite_with_trusted_base_url(self, monkeypatch):
        resolve = self._resolve(monkeypatch, "https://dsa.example.com")
        assert resolve(self._MD) == (
            "📊 [fd_202612090900 查看正文](<https://dsa.example.com/fundamentals?report=fd_202612090900>)"
        )

    def test_strips_links_to_version_text_without_config(self, monkeypatch):
        """未配置可信站点地址 → PDF 剥链接保留版本文字（不产生相对 href）。

        版本号带反引号代码样式（issue #125 复审）：markdown2 会把裸
        ``fd_a_b`` 的 ``_…_`` 解析为强调、字符本体丢失，PDF 可打印文字
        里版本号不完整；代码 span 原样透传 `<code>`，pdftotext 可得完整
        版本号（ADR「保留名称和版本供查找」）。
        """
        resolve = self._resolve(monkeypatch, "")
        out = resolve(self._MD)
        assert out == "📊 `fd_202612090900` 查看正文"
        assert "/fundamentals?report=" not in out

    def test_strips_links_on_non_http_config(self, monkeypatch):
        resolve = self._resolve(monkeypatch, "file:///etc")
        out = resolve(self._MD)
        assert "(/fundamentals?report=" not in out
        assert "`fd_202612090900` 查看正文" in out

    def test_malformed_host_degrades_instead_of_raising(self, monkeypatch):
        """畸形 host（urlparse 解析异常）必须降级为文字，不使导出失败。"""
        resolve = self._resolve(monkeypatch, "http://[")
        out = resolve(self._MD)
        assert "`fd_202612090900` 查看正文" in out
        assert "(/fundamentals?report=" not in out

    def test_other_links_untouched(self, monkeypatch):
        resolve = self._resolve(monkeypatch, "https://dsa.example.com")
        md = ("[维度子报告](/api/v1/deep-research/reports/x/dims/business) "
              "[旧条目](/fundamentals?report=not-fd) [正文](/fundamentals?report=fd_202612090900)")
        out = resolve(md)
        assert "https://dsa.example.com/fundamentals?report=fd_202612090900" in out
        assert "(/api/v1/deep-research/reports/x/dims/business)" in out
        assert "(/fundamentals?report=not-fd)" in out


# ---------------------------------------------------------------------------
# 复审 Seam 7：父取消贯穿独立专项的真实模型/工具准入（issue #124）
# ---------------------------------------------------------------------------

class _FixedJsonAdapter:
    """固定模型响应适配器：响应经真实准入层（limited_completion）发送。

    只固定传输返回内容，不 mock researcher / run_agent_loop / 准入边界——
    真实 _run_explore、真实 run_agent_loop、真实 concurrency 准入全部执行。
    ``calls`` 记录调用尝试；``sent`` 只在真实出站（准入放行后执行传输调用）
    时增长——修复轮被取消准入拒绝时不增长。
    """

    def __init__(self, run: Any, content: str) -> None:
        self._run = run
        self._content = content
        self.calls: list[int] = []
        self.sent: list[int] = []

    def call_with_tools(self, messages: list, tools: Any, timeout: Any = None, **kwargs: Any) -> Any:
        from src.llm.concurrency import limited_completion
        from src.agent.llm_adapter import LLMResponse

        self.calls.append(len(messages))

        def _transport(**_kwargs: Any) -> Any:
            self.sent.append(1)
            return LLMResponse(content=self._content, provider="stub", model="stub/fixture", usage={})

        response = limited_completion(
            _transport, model="stub/fixture", messages=messages, timeout=float(timeout or 10.0),
        )
        if len(self.calls) == 1:
            # 第一次响应已真实返回之后用户取消父 run（SSE 取消的真实时点）。
            self._run.stop("cancelled")
        return response


class TestParentCancelStopsSpecialtyDispatch:
    """隔离清了 current_research 后，父取消经窄回调在真实准入边界生效。"""

    def _specialty_env(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Any:
        import src.config as config_mod
        from src.deep_research_dims import dim_cache

        cfg = config_mod.get_config()
        monkeypatch.setattr(cfg, "data_source_profile", "choice")
        monkeypatch.setattr(cfg, "enable_ifind_mcp", False)
        monkeypatch.setattr(dim_cache, "_CACHE_DIR", str(tmp_path / "dimcache"))
        # research 键非 None：run_business_agent 不走真实 get_stock_info 取数（零出站）。
        ctx = SimpleNamespace(fundamental={"research": {}}, quote={}, stock_name="样本")
        monkeypatch.setattr(
            "src.deep_research_dims.context.build_shared_context", lambda *args, **kwargs: ctx
        )
        return ctx

    def test_bad_json_repair_not_dispatched_after_parent_cancel(
        self, fundamentals_env, tmp_path, monkeypatch
    ):
        """真实执行器反例：第一次响应坏 JSON 且父已取消 → 修复轮请求不发起。"""
        from src.core.research_run import ResearchRun, ResearchStopped
        from src.services import deep_research_service

        svc = fundamentals_env
        self._specialty_env(monkeypatch, tmp_path)
        run = ResearchRun(600.0)
        adapter = _FixedJsonAdapter(run, "这不是 JSON 的回答")
        monkeypatch.setattr(deep_research_service, "_get_dual_track_adapter", lambda: adapter)

        with pytest.raises(ResearchStopped):  # 写档前 check 沿既有边界上抛
            svc.ensure_specialty_for_deep_research("600519", "贵州茅台", run=run)
        assert adapter.calls == [2, 4]  # 修复轮确实尝试了模型调用（非"没调用"假绿）
        assert adapter.sent == [1]  # 但只有首次真实出站；修复轮被取消准入拒绝
        rows, _ = get_db().list_fundamentals_reports("600519", limit=50, offset=0)
        assert rows == []  # 已取消轮次不落专项产物

    def test_tool_dispatch_entry_checks_parent_cancel(
        self, fundamentals_env
    ):
        """工具派发真实入口（_exec_single 的 execute 前）同样核对父取消。"""
        from src.agent.llm_adapter import ToolCall
        from src.agent.runner import _execute_tools
        from src.core.research_run import ResearchRun, parent_cancel_check

        run = ResearchRun(600.0)
        run.stop("cancelled")
        executed: list[str] = []

        class _Registry:
            def execute(self, name: str, **kwargs: Any) -> Any:
                executed.append(name)
                return {"ok": True}

        token = parent_cancel_check.set(run.check)
        try:
            results = _execute_tools(
                [ToolCall(id="t1", name="search_comprehensive_intel", arguments={})],
                _Registry(), 1, None, [], None, None, None,
            )
        finally:
            parent_cancel_check.reset(token)
        assert executed == []  # 取消后实际工具调用不发起（无外部取数）
        assert results and json.loads(results[0]["result_str"])["error"] == "用户已取消本次研究"

    def test_stopped_run_at_start_gate_still_raises(self, fundamentals_env):
        """开始门与采用锁语义保持：已取消 run 不启动专项。"""
        from src.core.research_run import ResearchRun, ResearchStopped

        run = ResearchRun(600.0)
        run.stop("cancelled")
        with pytest.raises(ResearchStopped):
            fundamentals_env.ensure_specialty_for_deep_research("600519", "贵州茅台", run=run)

    def test_record_deleted_before_link_lookup_not_served_with_empty_time(
        self, fundamentals_env, monkeypatch
    ):
        """ensure 二次查库无记录 → 不给链接、不返回空 created_at。"""
        svc = fundamentals_env
        monkeypatch.setattr(
            svc, "generate_fundamentals_report",
            lambda code, name, force_refresh=False, check=None: {
                "report_id": "fd_202612090907", "status": "success"},
        )
        monkeypatch.setattr(get_db(), "get_fundamentals_report", lambda rid: None)
        out = svc.ensure_specialty_for_deep_research("600519", "贵州茅台")
        assert out["status"] == "not_generated"
        assert "report_id" not in out
        assert "created_at" not in out


# ---------------------------------------------------------------------------
# 复审 Seam 8：同日复用的可读候选竞态（issue #124）
# ---------------------------------------------------------------------------

class TestSameDayReuseBodyRace:
    def _stub_generation(self, monkeypatch, svc):
        ctx = SimpleNamespace(fundamental={}, quote={}, stock_name="样本")
        monkeypatch.setattr("src.deep_research_dims.context.build_shared_context",
                            lambda *a, **k: ctx)
        monkeypatch.setattr(svc, "_research_dim", lambda *a, **k: _payload("ok", dim="business"))
        monkeypatch.setattr(svc, "_rule_dim",
                            lambda dim_id, code, name, ctx, position_text="": _payload("ok", dim=dim_id))

    def test_reuse_body_read_once_confirmed_content_survives_delete(
        self, fundamentals_env, monkeypatch
    ):
        """资格确认与成文之间文件被删：已确认内容照常返回（不再二次读取）。"""
        svc = fundamentals_env
        existing = _archive_specialty("fd_202612090908")
        self._stub_generation(monkeypatch, svc)

        reads: list[str] = []
        real_read = svc.read_report_body

        def _counting_read(record):
            reads.append(record["id"])
            body = real_read(record)
            # 资格确认读取成功后，历史删除抢在原二次读取之前（真实竞态时点）。
            Path(record["md_path"]).unlink(missing_ok=True)
            return body

        monkeypatch.setattr(svc, "read_report_body", _counting_read)
        out = svc.generate_fundamentals_report("600519", "贵州茅台")
        assert out["status"] == "already_exists"
        assert out["report_id"] == existing["id"]
        assert reads == [existing["id"]]  # 单次真实正文读取，无重复 I/O
        assert out["markdown"].strip()  # 已确认内容不受删除竞态影响

    def test_scan_skips_candidate_vanished_before_read(
        self, fundamentals_env, monkeypatch
    ):
        """读取前候选已消失：跳过该条（同既有资格语义），不 500 不复活。"""
        svc = fundamentals_env
        orphan = _archive_specialty("fd_202612090909")
        Path(orphan["md_path"]).unlink()
        self._stub_generation(monkeypatch, svc)
        out = svc.generate_fundamentals_report("600519", "贵州茅台")
        assert out["status"] not in ("already_exists",)
        assert out["report_id"] != orphan["id"]


# ---------------------------------------------------------------------------
# 复审 Seam 9：business 维度缓存的深研/独立分域（issue #124）
# ---------------------------------------------------------------------------

def _business_cache_payload(narrative: str) -> Dict[str, Any]:
    return {
        "dim": "business", "status": "ok", "narrative": narrative, "data_gaps": [],
        "business_model": {"经营模式": "测试模式"}, "main_products": {"产品": "测试产品"},
        "competitive_position": {"行业地位": "行业前列"}, "vs_market_leader": {},
    }


class TestBusinessCacheScopeSegment:
    """深研 scope 的 business 载荷（纯 iFinD）与独立专项（Choice 补充）分域。"""

    def _ifind_policy(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        import src.config as config_mod
        from src.deep_research_dims import dim_cache

        cfg = config_mod.get_config()
        monkeypatch.setattr(cfg, "data_source_profile", "choice")
        monkeypatch.setattr(cfg, "financial_primary_source", "ifind")
        monkeypatch.setattr(cfg, "enable_ifind_mcp", True)
        monkeypatch.setattr(dim_cache, "_CACHE_DIR", str(tmp_path / "dimcache"))

    def test_deep_scope_and_standalone_business_keys_do_not_cross(
        self, fundamentals_env, tmp_path, monkeypatch
    ):
        """真实缓存入口：深研写入对独立不可见、独立写入对深研不可见。"""
        from src.core.research_run import ResearchRun
        from data_provider.base import ifind_deep_research_scope_active
        from src.deep_research_dims.dim_cache import load_cached_dim, save_cached_dim

        self._ifind_policy(monkeypatch, tmp_path)
        run = ResearchRun(600.0)
        with run.bind():
            assert ifind_deep_research_scope_active(False) is True
            save_cached_dim("600519", "business", _business_cache_payload("深研 iFinD 收敛版"))
            assert (load_cached_dim("600519", "business") or {}).get("narrative") == "深研 iFinD 收敛版"
        # 独立身份（联动专项独立身份同形）：深研键不命中，照常独立研究。
        assert load_cached_dim("600519", "business") is None
        save_cached_dim("600519", "business", _business_cache_payload("独立 Choice 补充版"))
        assert (load_cached_dim("600519", "business") or {}).get("narrative") == "独立 Choice 补充版"
        with run.bind():
            assert (load_cached_dim("600519", "business") or {}).get("narrative") == "深研 iFinD 收敛版"
        files = sorted(p.name for p in Path(tmp_path, "dimcache").glob("600519_*_business.json"))
        assert len(files) == 2
        assert any("_deepscope" in name for name in files)
        assert any("_deepscope" not in name for name in files)

    def test_scope_segment_ignores_http_financial_toggle(
        self, fundamentals_env, tmp_path, monkeypatch
    ):
        """范围段只认深研身份谓词；HTTP 财务开关不参与（同日专项缓存资格不因开关分裂）。"""
        from src.core.research_run import ResearchRun
        from src.deep_research_dims.dim_cache import _cache_path

        self._ifind_policy(monkeypatch, tmp_path)
        run = ResearchRun(600.0)
        monkeypatch.setattr(
            "data_provider.ifind_http_daily_adapter.ifind_http_daily_enabled", lambda: False
        )
        with run.bind():
            deep_off = _cache_path("600519", "business")
        monkeypatch.setattr(
            "data_provider.ifind_http_daily_adapter.ifind_http_daily_enabled", lambda: True
        )
        with run.bind():
            deep_on = _cache_path("600519", "business")
        assert "_deepscope" in deep_off and "_deepscope" in deep_on
        assert ("_httpfin_deepscope" in deep_on) and ("_httpfin_deepscope" not in deep_off)

    def test_non_ifind_primary_source_keeps_key_shape(
        self, fundamentals_env, tmp_path, monkeypatch
    ):
        """非 iFinD 主源（choice/legacy）：深研与非深研来源无差异，键形状不变。"""
        import src.config as config_mod
        from src.core.research_run import ResearchRun
        from src.deep_research_dims.dim_cache import _cache_path

        self._ifind_policy(monkeypatch, tmp_path)
        cfg = config_mod.get_config()
        monkeypatch.setattr(cfg, "financial_primary_source", "choice")
        run = ResearchRun(600.0)
        with run.bind():
            assert "_deepscope" not in _cache_path("600519", "business")
        assert "_deepscope" not in _cache_path("600519", "business")


# ---------------------------------------------------------------------------
# 复审 Seam 10：中断成文保留已完成的主结果（issue #124）
# ---------------------------------------------------------------------------

class TestInterruptedWriteupSnapshot:
    """专项期间取消：终读/终稿经 run 快照进冻结报告，只保留已实际完成的结论。"""

    def _stopped_run(self) -> Any:
        from src.core.research_run import ResearchRun
        from src.deep_research_dims.context import SharedContext
        from src.schemas.deep_research_dims import parse_dim

        run = ResearchRun(600.0)
        run.dimensions = {
            dim_id: parse_dim(dim_id, _payload("ok", dim=dim_id))
            for dim_id in ("signal", "data", "plan", "phase", "history", "six_dim",
                           "bayesian", "conclusion", "supply_chain", "scenarios",
                           "fundamental", "business", "sector", "technical", "capital",
                           "sentiment", "us_china")
        }
        run.context = SharedContext("600519", "样本", "2026-12-09T12:00:00")
        run.stop("cancelled")
        return run

    def test_freeze_keeps_completed_writeup(self):
        from src.agent.deep_research.orchestrator import _interrupted_result
        from src.schemas.deep_research_dims import ACTIVE_DIM_IDS

        run = self._stopped_run()
        run.adopt_interrupted_writeup("已完成终读结论文本。", {"title_angle": "经理观点标题"})
        result = _interrupted_result(run, "600519", "样本", set(ACTIVE_DIM_IDS), "rid")
        assert result.status == "partial"
        assert "已完成终读结论文本" in result.markdown  # 冻结报告保留已完成的终读

    def test_adopt_once_freezes_not_replaced(self):
        from src.core.research_run import ResearchRun

        run = ResearchRun(600.0)
        run.adopt_interrupted_writeup("首次结论", {"title_angle": "a"})
        run.adopt_interrupted_writeup("晚到结论", {"title_angle": "b"})
        snap = run.interrupted_writeup_snapshot()
        assert snap["final_conclusion"] == "首次结论"  # 首次采纳冻结，晚到不替换
        assert snap["manager_writeup"] == {"title_angle": "a"}


# ---------------------------------------------------------------------------
# 维度子档截断防护（issue #125 定点复审）：内容值内一行 `## ` 让
# split_dim_sections 提前截断 section——标记块未完整承载时发布主文保留全部
# 明细，正常两份写全时照常去重。
# ---------------------------------------------------------------------------

class TestDimSubreportTruncationGuard:
    def _rendered_with_heading_inside_marker(self) -> str:
        """真实 build_view/render_markdown：业务值含 `## 二级标题` 行，
        该行落在 dsa-mv 标记块内部（截断源）。"""
        from src.deep_research_dims.render import build_view, render_markdown
        from src.schemas.deep_research_dims import parse_dim

        def dim(dim_id: str, **extra: Any):
            status = extra.pop("status", "ok")
            return parse_dim(dim_id, _payload(status, dim=dim_id, **extra))

        dims = {
            "signal": dim("signal", rating="中性", confidence="中"),
            "data": dim("data"), "intel": dim("intel"), "plan": dim("plan"),
            "phase": dim("phase"), "history": dim("history"), "six_dim": dim("six_dim"),
            "bayesian": dim("bayesian"), "conclusion": dim("conclusion"),
            "supply_chain": dim("supply_chain"), "scenarios": dim("scenarios"),
            "fundamental": dim("fundamental", health_score=72.0),
            "business": dim("business", business_model={"经营模式": "证据 A\n## 二级标题\n本轮唯一证据 B"},
                            main_products={"产品": "测试产品"},
                            competitive_position={"行业地位": "行业前列"}),
            "sector": dim("sector"), "technical": dim("technical"), "capital": dim("capital"),
            "sentiment": dim("sentiment"), "us_china": dim("us_china"),
        }
        view = build_view(
            "贵州茅台", "600519", "2026-12-09T12:00:00", [], dims, [],
            report_id="600519_202612091200",
            fund_specialty={"status": "generated", "report_id": "fd_202612090900", "created_at": "x"},
            financial_specialty={"status": "generated", "report_id": "fa_20261209090000_1", "created_at": "x"},
        )
        return render_markdown(view)

    def test_truncated_marker_block_keeps_full_main(self, monkeypatch, tmp_path):
        """子稿因 `## ` 截断只承载标记块前半段 → 不删主文标记块（证据 B 在
        发布主文保留）；子报告文件本身仍写成功（部分内容可定位）。"""
        from src.deep_research_dims.render import split_movable_business_profile
        from src.services.deep_research_service import DeepResearchService

        md = self._rendered_with_heading_inside_marker()
        assert md.count("<!-- dsa-mv:begin -->") == 2
        monkeypatch.setattr(
            __import__("src.services.deep_research_service", fromlist=["get_deep_research_dir"]),
            "get_deep_research_dir", lambda: tmp_path,
        )
        service = DeepResearchService.__new__(DeepResearchService)  # 无状态方法
        ok = service._write_dim_reports("600519_202612091200", md, "贵州茅台", "600519")
        # 截断：END 未落入任何 section → 未承载全部标记块 → 主文不删
        # （服务层据此发布完整文 markdown_dim，发布主文保留全部明细）
        assert ok is False
        biz_text = (tmp_path / "600519_202612091200_dim_business.md").read_text(encoding="utf-8")
        assert "证据 A" in biz_text and "本轮唯一证据 B" not in biz_text  # 子稿确实截断
        _main, full = split_movable_business_profile(md)
        assert "本轮唯一证据 B" in full  # 回退发布用的完整文保留全部明细

    def test_full_subreports_keep_normal_dedup(self, monkeypatch, tmp_path):
        """无 `## ` 截断的正常渲染：两份都写全 → 主文照常去重（不重复）。"""
        from src.deep_research_dims.render import split_movable_business_profile
        from src.services.deep_research_service import DeepResearchService

        md = _render_view(
            {"status": "generated", "report_id": "fd_202612090900", "created_at": "x"},
        )
        monkeypatch.setattr(
            __import__("src.services.deep_research_service", fromlist=["get_deep_research_dir"]),
            "get_deep_research_dir", lambda: tmp_path,
        )
        service = DeepResearchService.__new__(DeepResearchService)
        ok = service._write_dim_reports("600519_202612091200", md, "贵州茅台", "600519")
        assert ok is True
        main, full = split_movable_business_profile(md)
        assert "测试模式" not in main  # 正常去重照常
        assert "测试模式" in full
