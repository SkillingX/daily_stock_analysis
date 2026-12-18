# -*- coding: utf-8 -*-
"""issue #124 端到端：真实 SSE → 存档 → 按 ID GET（同股两版与固定版本链接）。

loopback uvicorn + httpx 传输（``test_deep_research_lifecycle`` 同形态），挂深研
与基本面两个 router；SQLite、报告存档、模板渲染、按 ID 读取、维度子报告切分
全部真实执行。外部研究员/历史网络用固定输入替代（不出站、不上线、不依赖供
应商 fixture）：

- 双轨编排只把昂贵维度构建替换为合成 dims（``orchestrator._run_dual_track``），
  ``run_dual_track`` 真实 wrapper（bind/取消折叠/冻结渲染）、生产准入判定
  ``_fund_specialty_admitted``、真实 ``_link_specialty``、真实
  ``build_view``/``render_markdown`` 全部执行——不复制资格谓词、不绕开生产编排；
- 基本面独立入口 patch ``context.build_shared_context``（固定零出站上下文）与
  ``fundamentals_service._research_dim``（固定合格 business payload）——规则
  维度构建器、存档写入、同日去重照常真实执行。

同股两版语义：
- 独立生成合格专项 → 完整深研（SSE）关联它 → 双侧按 ID GET 同一版本；
- 再次普通完整深研命中报告级日缓存：cache_hit=True、同一主报告 ID、原专项
  链接（用双轨调用计数区分真日缓存与复用候选，partial 复用不算命中）；
- 强制刷新深研跳过复用、独立生成新版本，旧深研仍指向原版；
- 快速版（维度子集）不联动；
- 主报告可见拆分：business 详文进维度子报告，发布主文去除重复详文；
- 取消/预算边界：快照返回时父已取消不派发模型；已采纳状态在冻结报告可见。
"""
from __future__ import annotations

import json
import re
import socket
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, Iterator, Tuple
from uuid import uuid4

import httpx
import pytest
import uvicorn


def _full_dim_payloads() -> Dict[str, Dict[str, Any]]:
    """18 维最小可渲染 payload（真实 parse_dim 校验通过）。

    capital 固定降级：报告级日缓存的资金截至日边界谓词对降级资金不设限，
    保证第二次普通深研稳定命中日缓存（而非越界 miss 重新生成）。
    """
    def dim(dim_id: str, **extra: Any) -> Dict[str, Any]:
        return {"dim": dim_id, "status": "ok", "narrative": f"{dim_id} 叙述", "data_gaps": [], **extra}

    return {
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
        "fundamental": dim("fundamental"),
        "business": dim("business", business_model={"经营模式": "测试模式"}, main_products={"产品": "测试产品"},
                        product_segments={}, competitive_position={"行业地位": "行业前列"}, vs_market_leader={}),
        "sector": dim("sector"),
        "technical": dim("technical"),
        "capital": dim("capital", status="degraded", degraded_reason="fixture 固定降级"),
        "sentiment": dim("sentiment"),
        "us_china": dim("us_china"),
    }


_BUSINESS_PAYLOAD = _full_dim_payloads()["business"]


def _make_fake_inner(observed: Dict[str, int]):
    """合成 dims 的 ``_run_dual_track`` 替身：准入/联动/渲染用生产实现。

    仅替换昂贵维度构建；``run_dual_track`` 真实 wrapper、生产准入判定
    ``_fund_specialty_admitted``、真实 ``_link_specialty``、
    真实渲染照常执行。可注入 ``pre_render`` 钩子供取消边界测试在成文前
    停止 run（模拟快照返回时父已取消之后的阶段）。
    """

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
            run.dimensions = dims_env  # 冻结渲染可复用的已完成维度（生产由研究员登记）
            observed["run"] = run  # 取消边界测试在快照桩里按此 run 取消
        if pre_specialty is not None:
            # 生产顺序模拟：终读/终稿已完成（专项派发前 adopt 进 run 快照）。
            pre_specialty(run)
        fund_specialty = None
        if _fund_specialty_admitted(report_id, dims_filter):  # 生产准入判定入口
            fund_specialty = _link_specialty("fund", stock_code, stock_name, force_refresh, run)
        if run is not None:
            observed["parent_ctx_restored"] = current_research.get() is run
        if pre_render is not None:
            pre_render(run)
        view = build_view(
            stock_name, stock_code, "2026-12-09T12:00:00", [], dims_env, [],
            report_id=str(report_id or ""),
            fund_specialty=fund_specialty,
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
) -> Iterator[Tuple[str, Dict[str, int]]]:
    """loopback 深研 + 基本面服务（固定维度输入，业务边界真实执行，零出站）。"""
    from src.agent.deep_research import orchestrator
    from src.deep_research_dims import context as context_mod
    from src.services import deep_research_service as service
    from src.services import fundamentals_service
    from src.storage import DatabaseManager
    import src.storage as storage_mod
    from api.v1.endpoints import deep_research, fundamentals

    cfg = __import__("src.config", fromlist=["get_config"]).get_config()
    monkeypatch.setattr(cfg, "deep_research_engine", "dual_track")
    monkeypatch.setattr(cfg, "deep_research_timeout_seconds", 120.0)
    monkeypatch.setattr(cfg, "litellm_model", "openai/fixture")
    monkeypatch.setattr(cfg, "agent_litellm_model", "openai/fixture")
    monkeypatch.setattr(cfg, "llm_model_list", [])
    monkeypatch.setattr(cfg, "is_agent_available", lambda: True)
    monkeypatch.setattr(service, "_dual_track_adapter", SimpleNamespace())  # fake 不使用
    monkeypatch.setattr(service, "_DEEP_RESEARCH_DIR", tmp_path / "reports")
    monkeypatch.setattr(service, "_report_cache", {})
    monkeypatch.setattr(DatabaseManager, "_instance", None)
    database = DatabaseManager(f"sqlite:///{tmp_path / 'reports.sqlite'}")
    monkeypatch.setattr(service, "get_db", lambda: database)
    monkeypatch.setattr(storage_mod, "get_db", lambda: database)
    monkeypatch.setattr(fundamentals_service, "_REPORT_DIR", tmp_path / "fundamentals")
    monkeypatch.setattr(fundamentals, "get_db", lambda: database)
    # 独立基本面入口：固定零出站上下文 + 固定合格 business 研究；
    # 规则维度（sector/fundamental 构建器）、存档、同日去重照常真实执行。
    ctx = SimpleNamespace(fundamental={}, quote={"price": 50.0}, stock_name="样本")
    monkeypatch.setattr(context_mod, "build_shared_context", lambda *args, **kwargs: ctx)
    monkeypatch.setattr(fundamentals_service, "_research_dim",
                        lambda *args, **kwargs: dict(_BUSINESS_PAYLOAD))

    observed: Dict[str, Any] = {"dual_track_calls": 0}
    monkeypatch.setattr(orchestrator, "_run_dual_track", _make_fake_inner(observed))
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    app = __import__("fastapi").FastAPI()
    app.include_router(deep_research.router, prefix="/api/v1/deep-research")
    app.include_router(fundamentals.router, prefix="/api/v1/fundamentals")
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


def _sse_events(response: httpx.Response) -> list[dict[str, Any]]:
    return [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]


def _done(events: list[dict[str, Any]]) -> dict[str, Any]:
    return next(e for e in events if e.get("type") == "done")


def _post_full_sse(client: httpx.Client, payload: dict[str, Any]) -> httpx.Response:
    with client.stream("POST", "/api/v1/deep-research/generate/stream", json=payload, timeout=30) as response:
        assert response.status_code == 200
        body = response.read().decode("utf-8")
    return httpx.Response(200, text=body)


def _generate_specialty(client: httpx.Client) -> str:
    created = client.post(
        "/api/v1/fundamentals/generate", params={"stock_code": "600519", "stock_name": "样本"},
    ).json()
    assert created["report_id"], created
    return created["report_id"]


def _full_sse(client: httpx.Client, **extra: Any) -> dict[str, Any]:
    return _done(_sse_events(_post_full_sse(client, {
        "stock_code": "600519", "stock_name": "样本", "run_id": uuid4().hex, **extra,
    })))


def _linked_ids(markdown: str) -> set[str]:
    return set(re.findall(r"/fundamentals\?report=(fd_\d{12}(?:_\d+)?)", markdown))


class TestSpecialtyLinkEndToEnd:
    @pytest.mark.parametrize(
        ("comparison", "has_table"),
        [
            ("同业口径待核对", False),
            (["同业口径待核对"], False),
            ({"口径说明": "同业口径待核对"}, False),
            ([{"metric": "同比增速", "本公司": "0%", "leader": "-1%", "level": "中性"}, "同业口径待核对"], True),
        ],
        ids=["text", "text-list", "mapping", "mixed-rows"],
    )
    def test_full_deep_research_archives_text_comparison(
        self,
        specialty_http: tuple[str, dict[str, int]],
        monkeypatch: pytest.MonkeyPatch,
        comparison: str | dict[str, str] | list[str | dict[str, str]],
        has_table: bool,
    ) -> None:
        from src.services import fundamentals_service

        payload = {**_BUSINESS_PAYLOAD, "vs_market_leader": {"comparison": comparison}}
        monkeypatch.setattr(fundamentals_service, "_research_dim", lambda *args, **kwargs: payload)

        base, _ = specialty_http
        with httpx.Client(base_url=base, timeout=30, trust_env=False) as client:
            done = _full_sse(client)
            linked_ids = _linked_ids(done["markdown"])
            assert len(linked_ids) == 1
            fd_id = linked_ids.pop()
            saved = client.get(f"/api/v1/fundamentals/reports/{fd_id}").raise_for_status().json()
            markdown = saved["data"]["markdown"]
            assert "同业口径待核对" in markdown
            assert ("**与龙头对比表**" in markdown) is has_table
            if has_table:
                assert "| 同比增速 | 0% | -1% | 中性 |" in markdown
            else:
                assert "**对比说明**" in markdown

            assert _generate_specialty(client) == fd_id

    def test_full_deep_research_links_existing_specialty_through_sse(
        self, specialty_http: Tuple[str, Dict[str, int]]
    ):
        """独立生成专项 → 完整深研（SSE）关联它 → 按 ID GET 双侧 200 且同一版本。"""
        base, observed = specialty_http
        with httpx.Client(base_url=base, timeout=30, trust_env=False) as client:
            fd_id = _generate_specialty(client)

            done = _full_sse(client)
            assert done["report_id"]
            assert done.get("cache_hit") is not True  # 首次生成，不是日缓存命中
            assert f"/fundamentals?report={fd_id}" in done["markdown"]  # 关联固定版本
            assert observed["dual_track_calls"] == 1
            assert observed["parent_ctx_restored"] is True  # 父上下文恢复

            detail = client.get(f"/api/v1/deep-research/reports/{done['report_id']}")
            assert detail.status_code == 200
            saved_md = detail.json()["data"]["markdown"]
            assert f"/fundamentals?report={fd_id}" in saved_md

            fd_detail = client.get(f"/api/v1/fundamentals/reports/{fd_id}")
            assert fd_detail.status_code == 200
            assert (fd_detail.json()["data"]["markdown"] or "").strip()  # 存档正文可读

    def test_main_publishes_deduped_profile_dim_subreport_keeps_details(
        self, specialty_http: Tuple[str, Dict[str, int]]
    ):
        """可见拆分（真实模板→派生→SSE/存档→维度稿）：发布主文无业务详文，
        实际业务子报告保留，财务/板块完整。"""
        base, _observed = specialty_http
        with httpx.Client(base_url=base, timeout=30, trust_env=False) as client:
            done = _full_sse(client)
            rid = done["report_id"]
            assert rid
            main_md = done["markdown"]
            assert "测试模式" not in main_md  # 经营模式详情拆出
            assert "测试产品" not in main_md  # 主营产品详情拆出
            assert "叙述" in main_md  # 关键判断保留
            assert "<!-- dsa-mv" not in main_md  # 发布主文不带机器标记

            # 业务维度子报告（从同一渲染的完整文切分）保留明细
            dim_resp = client.get(f"/api/v1/deep-research/reports/{rid}/dims/business")
            assert dim_resp.status_code == 200
            dim_md = dim_resp.text if isinstance(dim_resp.text, str) and "测试模式" in dim_resp.text \
                else dim_resp.json().get("data", {}).get("markdown", "")
            assert "测试模式" in dim_md
            assert "测试产品" in dim_md

            # 落盘主报告（详情入口读同一文件）同样无详文
            detail = client.get(f"/api/v1/deep-research/reports/{rid}").json()["data"]["markdown"]
            assert "测试模式" not in detail
            # 财务/板块正文不受拆分影响（#125 范围；详情入口已剥 dim 注释行，
            # F1 叙述经渲染词条中文化后为「财务 叙述」）
            assert "财务 叙述" in detail

    def test_second_normal_deep_research_hits_day_cache(
        self, specialty_http: Tuple[str, Dict[str, int]]
    ):
        """再次普通完整深研命中整份日缓存：cache_hit、同一主报告 ID、原专项链接。

        双轨调用计数保持 1——第二次没有进入双轨，真日缓存命中而非 partial
        复用候选替代。
        """
        base, observed = specialty_http
        with httpx.Client(base_url=base, timeout=30, trust_env=False) as client:
            fd_id = _generate_specialty(client)

            first = _full_sse(client)
            assert first["report_id"]
            assert f"/fundamentals?report={fd_id}" in first["markdown"]

            second = _full_sse(client)
            assert second["cache_hit"] is True
            assert second["report_id"] == first["report_id"]  # 同一主报告 ID
            assert f"/fundamentals?report={fd_id}" in second["markdown"]
            assert observed["dual_track_calls"] == 1

            rows = client.get(
                "/api/v1/fundamentals/reports", params={"stock_code": "600519"},
            ).json()["data"]
            assert len(rows) == 1  # 不为第二次深研新存档专项

    def test_force_refresh_deep_research_archives_new_version(
        self, specialty_http: Tuple[str, Dict[str, int]]
    ):
        """强制刷新深研跳过复用 → 独立生成新版本；旧深研仍指向原版。"""
        base, _observed = specialty_http
        with httpx.Client(base_url=base, timeout=30, trust_env=False) as client:
            fd_first = _generate_specialty(client)
            normal = _full_sse(client)
            normal_rid = normal["report_id"]
            assert normal_rid
            assert f"/fundamentals?report={fd_first}" in normal["markdown"]

            refreshed = _full_sse(client, force_refresh=True)
            refreshed_ids = _linked_ids(refreshed["markdown"])
            assert refreshed_ids and fd_first not in refreshed_ids
            fd_new = next(iter(refreshed_ids))
            new_detail = client.get(f"/api/v1/fundamentals/reports/{fd_new}")
            assert new_detail.status_code == 200
            assert (new_detail.json()["data"]["markdown"] or "").strip()  # 新版正文可读
            # 旧深研详情仍指向原版专项
            old_detail = client.get(f"/api/v1/deep-research/reports/{normal_rid}").json()["data"]["markdown"]
            assert _linked_ids(old_detail) == {fd_first}
            rows = client.get(
                "/api/v1/fundamentals/reports", params={"stock_code": "600519"},
            ).json()["data"]
            assert len(rows) == 2  # 原版 + 强刷新版并存

    def test_subset_request_does_not_link_specialty(
        self, specialty_http: Tuple[str, Dict[str, int]]
    ):
        """快速版/维度子集（非完整请求）不联动专项（生产准入判定拒绝）。"""
        base, _observed = specialty_http
        with httpx.Client(base_url=base, timeout=30, trust_env=False) as client:
            _generate_specialty(client)
            events = _sse_events(_post_full_sse(client, {
                "stock_code": "600519", "stock_name": "样本", "run_id": uuid4().hex,
                "dims": ["business"],
            }))
            md = _done(events)["markdown"]
            assert "基本面专项报告" not in md
            assert "/fundamentals?report=" not in md


class TestSpecialtyArchiveIdentity:
    """存档身份反例（issue #124 审查）：缺正文记录与已删除 ID 的固定链接语义。"""

    def test_record_without_file_is_not_served_or_reused(
        self, specialty_http: Tuple[str, Dict[str, int]]
    ):
        """只丢正文文件（DB 记录在）：详情 404、深研关联不复用而独立生成新版本。"""
        base, _observed = specialty_http
        with httpx.Client(base_url=base, timeout=30, trust_env=False) as client:
            fd_id = _generate_specialty(client)
            record = client.get(f"/api/v1/fundamentals/reports/{fd_id}").json()["data"]
            Path(record["md_path"]).unlink()

            dead = client.get(f"/api/v1/fundamentals/reports/{fd_id}")
            assert dead.status_code == 404  # 详情入口按真实文件状态，不以空正文掩盖

            done = _full_sse(client)  # 缺正文候选无复用资格 → 本轮独立生成新版本
            linked_ids = _linked_ids(done["markdown"])
            assert linked_ids and fd_id not in linked_ids  # 不复用缺正文 ID，也不复活其链接
            revived = client.get(f"/api/v1/fundamentals/reports/{next(iter(linked_ids))}")
            assert revived.status_code == 200
            assert (revived.json()["data"]["markdown"] or "").strip()

    def test_blank_body_matches_missing_file_semantics(
        self, specialty_http: Tuple[str, Dict[str, int]]
    ):
        """零字节正文：详情与下载一致 404（版本不可用），深研不选它。"""
        base, _observed = specialty_http
        with httpx.Client(base_url=base, timeout=30, trust_env=False) as client:
            fd_id = _generate_specialty(client)
            record = client.get(f"/api/v1/fundamentals/reports/{fd_id}").json()["data"]
            Path(record["md_path"]).write_text("", encoding="utf-8")
            assert client.get(f"/api/v1/fundamentals/reports/{fd_id}").status_code == 404
            download = client.get(f"/api/v1/fundamentals/reports/{fd_id}/markdown")
            assert download.status_code == 404  # 详情/下载同口径

            done = _full_sse(client)
            assert fd_id not in _linked_ids(done["markdown"])  # 深研不选空白版本

    def test_regenerate_after_delete_does_not_revive_old_id(
        self, specialty_http: Tuple[str, Dict[str, int]]
    ):
        """正常删除旧专项后同分钟重新生成：新 ID 全新，旧固定链接保持不可用。"""
        base, _observed = specialty_http
        with httpx.Client(base_url=base, timeout=30, trust_env=False) as client:
            old_id = _generate_specialty(client)
            assert client.delete(f"/api/v1/fundamentals/reports/{old_id}").status_code in (200, 204)
            new_id = _generate_specialty(client)
            assert new_id != old_id  # 随机纯数字后缀，不复用已删除 ID
            assert client.get(f"/api/v1/fundamentals/reports/{old_id}").status_code == 404
            assert client.get(f"/api/v1/fundamentals/reports/{new_id}").status_code == 200


class TestCancelledRunBoundary:
    """取消/预算边界（issue #124）：快照返回时父已取消不派发模型；
    已采纳状态在冻结报告可见；取消后不落新产物。"""

    def test_cancel_during_snapshot_stops_specialty_dispatch(
        self, specialty_http: Tuple[str, Dict[str, int]], monkeypatch: pytest.MonkeyPatch
    ):
        """共享快照返回时父已取消 → 无 business 模型派发、无新存档、
        冻结部分报告不显示未采纳专项（业务明细保留在主报告）。"""
        from src.deep_research_dims import context as context_mod
        from src.services import fundamentals_service

        base, observed = specialty_http
        dispatched: list = []

        def _ctx(*args: Any, **kwargs: Any):
            run = observed.get("run")
            if run is not None:
                run.stop("cancelled")  # 快照返回时父已取消（可重放确定点）
            return SimpleNamespace(fundamental={}, quote={}, stock_name="样本")

        def _research(*args: Any, **kwargs: Any):
            dispatched.append(args)
            return dict(_BUSINESS_PAYLOAD)

        monkeypatch.setattr(context_mod, "build_shared_context", _ctx)
        monkeypatch.setattr(fundamentals_service, "_research_dim", _research)
        with httpx.Client(base_url=base, timeout=30, trust_env=False) as client:
            done = _full_sse(client)
            rows = client.get(
                "/api/v1/fundamentals/reports", params={"stock_code": "600519"},
            ).json()["data"]
        assert dispatched == []  # 取消后无后续模型派发
        assert rows == []  # 已取消轮次不落任何专项产物
        assert done["status"] == "partial"
        assert done.get("end_reason") == "cancelled"
        # 已尝试而未采纳 → 冻结报告如实呈现「未生成」缺口（issue #125 复审
        # 按 #123 标记，不退化为无行）
        assert "📊 基本面专项报告：**未生成**（研究已停止，基本面专项未完成，可在基本面分析模块单独生成）" in done["markdown"]
        assert "测试模式" in done["markdown"]  # 业务明细保留在主报告

    def test_accepted_specialty_visible_in_cancelled_partial_report(
        self, specialty_http: Tuple[str, Dict[str, int]], monkeypatch: pytest.MonkeyPatch
    ):
        """专项已关联采纳后父超时 → 冻结（部分）主报告仍显示已采纳版本。"""
        from src.agent.deep_research import orchestrator
        from src.core.research_run import ResearchStopped

        base, observed = specialty_http
        fixture_fake = orchestrator._run_dual_track  # fixture 注入的合成维度替身
        with httpx.Client(base_url=base, timeout=30, trust_env=False) as client:
            fd_id = _generate_specialty(client)

        def inner_then_budget_stop(*args: Any, **kwargs: Any):
            from src.core.research_run import current_research

            run = current_research.get()
            out = fixture_fake(*args, **kwargs)
            if run is not None and getattr(out, "success", False):
                # 采纳已完成（真实 _link 已把状态写入 run 锁内快照）；预算在
                # 成文前瞬间耗尽（可重放确定点）——冻结路径接管。
                run.stop("report_budget")
                raise ResearchStopped(run.reason_text)
            return out

        monkeypatch.setattr(orchestrator, "_run_dual_track", inner_then_budget_stop)
        with httpx.Client(base_url=base, timeout=30, trust_env=False) as client:
            done = _full_sse(client)
        assert done["status"] == "partial"
        assert f"/fundamentals?report={fd_id}" in done["markdown"]  # 已采纳状态可见
        assert done.get("end_reason") == "report_budget"  # 如实携带结束原因

    def test_cancel_during_specialty_keeps_completed_writeup(
        self, specialty_http: Tuple[str, Dict[str, int]], monkeypatch: pytest.MonkeyPatch
    ):
        """专项期间取消：专项派发前已完成的终读/终稿经 run 快照保留在冻结报告。

        生产顺序模拟：终读结论与经理终稿先于专项派发完成（pre_specialty 钩子
        对应 ``_run_dual_track`` 的 adopt 快照点）；共享快照返回时父已取消
        （可重放确定点）→ 专项不派发、冻结路径接管，成文边界只保留已实际
        完成的结论。
        """
        from src.agent.deep_research import orchestrator
        from src.deep_research_dims import context as context_mod

        base, observed = specialty_http
        fixture_fake = orchestrator._run_dual_track

        base_payloads = _full_dim_payloads

        def _ok_dim_payloads() -> Dict[str, Dict[str, Any]]:
            # 终读/终稿进正文按既有证据门槛（investment_available：五维全 ok）。
            # 仅本测试放宽 fixture 的固定资金降级，不影响其他日缓存用例。
            payloads = base_payloads()
            payloads["capital"] = {"dim": "capital", "status": "ok", "narrative": "资金叙述", "data_gaps": []}
            return payloads

        monkeypatch.setattr(sys.modules[__name__], "_full_dim_payloads", _ok_dim_payloads)

        def inner_writeup_then_cancel(*args: Any, **kwargs: Any):
            kwargs["pre_specialty"] = lambda run: run.adopt_interrupted_writeup(
                "取消前已完成的终读结论。", {"title_angle": "取消前完成的经理标题"}
            )
            return fixture_fake(*args, **kwargs)

        monkeypatch.setattr(orchestrator, "_run_dual_track", inner_writeup_then_cancel)

        def _ctx(*args: Any, **kwargs: Any):
            run = observed.get("run")
            if run is not None:
                run.stop("cancelled")  # 快照返回时父已取消（专项未派发）
            return SimpleNamespace(fundamental={"research": {}}, quote={}, stock_name="样本")

        monkeypatch.setattr(context_mod, "build_shared_context", _ctx)
        with httpx.Client(base_url=base, timeout=30, trust_env=False) as client:
            done = _full_sse(client)
            rows = client.get(
                "/api/v1/fundamentals/reports", params={"stock_code": "600519"},
            ).json()["data"]
        assert done["status"] == "partial"
        assert done.get("end_reason") == "cancelled"
        assert rows == []  # 取消轮次不落专项产物（晚到专项不采纳）
        assert "取消前已完成的终读结论" in done["markdown"]  # 已完成主结果经快照保留
        assert "取消前完成的经理标题" in done["markdown"]
        # 结构化成文随返回对象出去（SSE done 消费 DualTrackResult），不只是 Markdown。
        assert done["final_conclusion"] == "取消前已完成的终读结论。"

    def test_early_cancel_before_specialty_block_fills_not_started_gaps(
        self, specialty_http: Tuple[str, Dict[str, int]], monkeypatch: pytest.MonkeyPatch
    ):
        """取消早于专项块（#123 Story11 / #126 复审）：已准入全量报告的冻结
        渲染补登三个「未启动」缺口（缺口统一在最终中断路径补登）；custom
        维度子集准入不成立，不发明缺口。"""
        from src.agent.deep_research import orchestrator

        base, observed = specialty_http
        fixture_fake = orchestrator._run_dual_track

        def inner_stop_before_specialty(*args: Any, **kwargs: Any):
            kwargs["pre_specialty"] = lambda run: run.stop("cancelled")
            return fixture_fake(*args, **kwargs)

        monkeypatch.setattr(orchestrator, "_run_dual_track", inner_stop_before_specialty)
        with httpx.Client(base_url=base, timeout=30, trust_env=False) as client:
            done = _full_sse(client)
        assert done["status"] == "partial"
        assert done.get("end_reason") == "cancelled"
        assert "📊 基本面专项报告：**未生成**（研究已停止，基本面专项未启动）" in done["markdown"]
        assert "📊 财务专项报告：**未生成**（研究已停止，财务专项未启动）" in done["markdown"]
        assert "📊 板块专项报告：**未生成**（研究已停止，板块专项未启动）" in done["markdown"]

        # quick/custom 维度子集：专项准入不成立（同一准入谓词），不补登缺口
        result = orchestrator.run_dual_track(
            "600519", "样本", object(), dims_filter={"phase"}, skip_narrations=True,
            write_cache=False, report_id="600519_20261209120000",
        )
        assert result.status == "partial"
        assert "专项报告" not in result.markdown
