# -*- coding: utf-8 -*-
"""基本面分析模块：复用 business/sector/financial 三研究员出专项报告（决策3：同步生成）。

与深度投研同源：研究员 Skill 直接复用 + dim_cache 快照红利（24h TTL）。
报告落盘 reports/fundamentals/ + SQLite fundamentals_reports。
"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime
from pathlib import Path
from time import monotonic
from typing import TYPE_CHECKING, Any, Callable, Dict, Optional, Tuple
from uuid import uuid4

from pydantic import ValidationError

if TYPE_CHECKING:
    from src.core.research_run import ResearchRun

logger = logging.getLogger(__name__)

# 深研联动专项为父 run 保留的收尾余量（秒）：专项截止取
# min(专项自身预算, 父截止-本余量)，主报告成文/落盘不因专项耗尽预算。
_DEEP_RUN_CLOSING_RESERVE_SECONDS = 30.0


class ReportBodyMissing(Exception):
    """记录在而正文缺失/零字节/纯空白（404 口径，与版本已删除同语义）。"""


_REPORT_DIR = Path(__file__).parent.parent.parent / "reports" / "fundamentals"
_ID_PATTERN = "fd_{ts:%Y%m%d%H%M}"


def get_fundamentals_dir() -> Path:
    _REPORT_DIR.mkdir(parents=True, exist_ok=True)
    return _REPORT_DIR


def _rule_dim(dim_id: str, code: str, name: str, ctx: Any, position_text: str = "") -> Dict[str, Any]:
    """规则维度（sector/fundamental）：走各自构建器（修复注册表 KeyError  bug）。

    sector 携带产业链/业务定位文本做基率二次匹配；fundamental 吃基本面快照。
    """
    try:
        if dim_id == "sector":
            from src.deep_research_dims.sector_dim import build_sector_dim

            dim = build_sector_dim(ctx, position_text or None)
            return dim.model_dump()
        if dim_id == "fundamental":
            from src.deep_research_dims.fundamental_dim import build_fundamental_dim

            return build_fundamental_dim(ctx).model_dump()
    except Exception as exc:  # noqa: BLE001
        logger.warning("[Fundamentals] 规则维度 %s 失败: %s", dim_id, exc)
    return {"dim": dim_id, "status": "degraded", "degraded_reason": "维度构建失败"}


def _position_text(business_payload: Dict[str, Any]) -> str:
    """从 business 产出提取定位文本（供 sector 基率二次匹配）。"""
    parts = []
    for key in ("competitive_position", "business_model"):
        value = (business_payload or {}).get(key)
        if isinstance(value, dict):
            parts.extend(str(v) for v in value.values() if isinstance(v, str))
        elif isinstance(value, str):
            parts.append(value)
    return " ".join(parts)[:400]


def _research_dim(dim_id: str, code: str, name: str, *, deadline: Optional[float] = None, force_refresh: bool = False, research: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """跑一个研究员；失败时保留供应商事实，降级章节不写成功缓存。"""
    from src.deep_research.researchers import REGISTRY, RUNNER_NAMES
    import src.agent.deep_research.orchestrator as orch

    from src.deep_research_dims.dim_cache import load_cached_dim, save_cached_dim

    cached = None if force_refresh else load_cached_dim(code, dim_id)
    if cached is not None:
        # 契约校验：旧 schema 缓存值（如 str 时代的 Dict 字段）非法即 miss 重算
        try:
            from src.schemas.deep_research_dims import parse_dim

            parse_dim(dim_id, cached)
            return cached
        except Exception:  # noqa: BLE001
            pass
    reason = "研究员不可用"
    vendor_research = dict(research or {})
    try:
        runner = getattr(orch, RUNNER_NAMES[dim_id])
        from src.services.deep_research_service import _get_dual_track_adapter
        out = runner(code, name, _get_dual_track_adapter(), None, 8, deadline=deadline, **({"research": research} if dim_id == "business" else {}))
        vendor_research.update(out.get("vendor_research") or {})
        if out.get("ok"):
            dim, _ = REGISTRY[dim_id].parser(out["data"], int(out.get("steps") or 0))
            dim = orch.restore_vendor_facts(dim_id, dim, vendor_research)
            payload = dim.model_dump()
            if dim.status == "ok":
                save_cached_dim(code, dim_id, payload)
            return payload
        error = str(out.get("error") or "")
        reason = "模型未成功完成研究，业务画像未完成"
        for marker, explanation in (("研究预算不足", "研究预算不足，保留已取得资料"),
                                    ("等待模型额度", "等待模型额度超时，尚未发送模型请求"),
                                    ("模型请求超时", "模型请求超时"),
                                    ("时限", "研究时限耗尽"), ("length", "模型输出被截断"),
                                    ("content_filter", "模型输出被服务商过滤"), ("JSON", "模型输出格式无效")):
            if marker in error:
                reason = explanation + "，业务画像未完成"
                break
    except Exception as exc:  # noqa: BLE001
        logger.warning("[Fundamentals] 研究员 %s 失败: %s", dim_id, exc)
        reason = "研究内容未通过格式校验，业务画像未完成" if isinstance(exc, ValidationError) else "研究员未成功完成，业务画像未完成"
    from src.schemas.deep_research_dims import DIM_MODELS
    dim = orch.restore_vendor_facts(dim_id, DIM_MODELS[dim_id](status="degraded", degraded_reason=reason), vendor_research)
    return dim.model_dump()


def _report_reuse_eligible(full: Dict[str, Any]) -> bool:
    """专项复用资格谓词（独立同日去重唯一判定，#125 同资格事实复用的单处复用点）。

    资格：dims_json 是合法对象 + 契约匹配 + 核心研究非降级 + 财务快照无
    来源错误 + 业务分部无错误。单条记录损坏（JSON 非 object/解码失败）只
    判该条不合格，不中止后续候选遍历。
    """
    from src.config import get_config
    try:
        dims = json.loads(full.get("dims_json") or "{}")
        if not isinstance(dims, dict):
            return False
    except (json.JSONDecodeError, ValueError, TypeError):
        return False
    contract = get_config().financial_cache_contract
    if contract != "legacy" and dims.get("_data_contract") != contract:
        return False
    if contract != "legacy" and (dims.get("business") or {}).get("status") == "degraded":
        return False
    financial = dims.get("financial") or {}
    if contract != "legacy" and any(field.get("source_errors") for field in (financial.get("financial_snapshot") or {}).values()):
        return False
    if ((dims.get("business") or {}).get("product_segments") or {}).get("errors"):
        return False
    return True


def read_report_body(record: Dict[str, Any]) -> str:
    """真实正文一次性读取（issue #124）。

    文件缺失（含记录无 ``md_path``）或正文零字节/纯空白 → ``ReportBodyMissing``
    （详情/下载按 404 口径，与版本已删除同语义）；权限、解码等实际读取故障
    原样抛出（``OSError`` / ``UnicodeDecodeError``），由调用方按读取失败呈现，
    不与「版本已删除」混同。复用扫描捕获并跳过任何不可读候选。
    """
    try:
        path = Path(record["md_path"])
    except (KeyError, TypeError) as exc:
        raise ReportBodyMissing("记录缺少正文路径") from exc
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise ReportBodyMissing(str(path)) from exc
    if not text.strip():
        raise ReportBodyMissing(str(path))
    return text


def _today_report_rows(code: str) -> list[Dict[str, Any]]:
    """今天已存档的同股完整记录（列表只含少量字段，逐条补查完整字段）。"""
    from datetime import date
    today = date.today().isoformat()[:10]  # "2026-10-05"
    from src.storage import get_db
    db = get_db()
    rows, _ = db.list_fundamentals_reports(code, limit=10, offset=0)
    fulls = []
    for r in rows:
        created = str(r.get("created_at") or "")
        if created.startswith(today):
            # 列表只返回少量字段，再查一次拿完整字段
            full = db.get_fundamentals_report(r["id"])
            if full:
                fulls.append(full)
    return fulls


def _same_day_reusable_report(code: str) -> Optional[Tuple[Dict[str, Any], str]]:
    """同日去重唯一入口：第一条资格合格且正文可读的当日记录（连已读正文）。

    独立生成去重与深研关联共用；单条候选不可读（缺失/空白/权限/解码）只
    跳过该条，不中止后续遍历。返回 ``(record, body)``——正文在资格确认的
    同一次读取中带回，消除"资格确认后再读一次"的删除竞态（issue #124
    复审）：两次读取之间文件被永久消失/历史删除时，复用路径不再对已确认
    内容抛读取故障。仅剩记录的版本不选中——该版对已链接方不可用，下次
    生成照常新存档（issue #124）。
    """
    try:
        for full in _today_report_rows(code):
            try:
                if _report_reuse_eligible(full):
                    return full, read_report_body(full)
            except (ReportBodyMissing, OSError, ValueError, KeyError):
                continue
    except Exception:  # noqa: BLE001
        pass
    return None


def _write_fundamentals_archive(
    code: str, name: str, dims: Dict[str, Any], created_at: datetime
) -> Tuple[Optional[str], str]:
    """专项存档的唯一写入实现：原子独占 ID/文件后渲染落盘、落库。

    独立生成与深研关联共用。ID 在分钟后接随机纯数字后缀
    （``fd_YYYYMMDDHHmm_uuid4``，仍符合详情白名单 ``^fd_\\d{12}(_\\d+)?$``）：
    微秒时钟标识跨秒会重复（审查复现 12:34:01.123456 删除后 12:34:02.123456
    重建拿到同一 ID，旧链接指向新正文），随机后缀使删除后重建必然拿到全新
    ID（旧固定链接永不复活）；候选冲突（同名文件/DB 行已占）时换新后缀重试。
    ``O_CREAT|O_EXCL`` 独占创建保留（板块 ``_claim_report_file`` 同思路），
    已有 DB 记录的 ID 直接跳过（分配不重用有记录但缺正文的 ID）；失败只清理
    本请求独占创建的文件，不覆盖、不误删他人存档。存档失败时 ``report_id``
    为 ``None``（markdown 仍返回，供生成入口如实返回产物）。
    """
    import os

    from src.storage import get_db

    base = _ID_PATTERN.format(ts=created_at)
    dir_ = get_fundamentals_dir()
    for _ in range(0, 100):
        rid = f"{base}_{uuid4().int}"
        path = dir_ / f"{rid}.md"
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        except FileExistsError:
            continue
        if get_db().get_fundamentals_report(rid) is not None:
            os.close(fd)
            path.unlink(missing_ok=True)
            continue
        try:
            md = _render_markdown(name or code, code, created_at.isoformat(timespec="seconds"), dims, rid)
        except Exception:
            os.close(fd)
            path.unlink(missing_ok=True)
            raise
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(md)
        except OSError as exc:
            logger.warning("[Fundamentals] 写报告文件失败 %s: %s", path, exc)
            path.unlink(missing_ok=True)
            return None, md
        ok = False
        try:
            ok = get_db().save_fundamentals_report(
                {
                    "id": rid, "stock_code": code, "stock_name": name or code,
                    "md_path": str(path),
                    "dims_json": json.dumps(dims, ensure_ascii=False, default=str),
                    "created_at": created_at,
                }
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("[Fundamentals] 落库失败: %s", exc)
        if not ok:
            path.unlink(missing_ok=True)
            return None, md
        return rid, md
    logger.warning("[Fundamentals] 分钟级 ID 后缀耗尽，存档放弃: %s", base)
    return None, ""


def ensure_specialty_for_deep_research(
    code: str, name: str, force_refresh: bool = False,
    run: Optional["ResearchRun"] = None,
) -> Dict[str, Any]:
    """完整双轨深研内关联同股基本面专项（issue #124，审查收敛后）。

    全部走既有独立生成入口：同日复用（其自身同日去重，资格谓词与独立去重
    单处共用，#125 的事实复用点）或真实独立研究存档。执行期**局部清除
    ``current_research``**——底层 ``ifind_deep_research_scope_active`` /
    ``http_financial_participation_active`` 等深研身份谓词只认该上下文变量，
    不清除会把独立生成误判为深研收敛（来源阻断根因）；父 run 只经显式检查
    控制开始（``run.check``）与采纳（``ResearchRun`` 锁内核对），另经仅用于
    取消/模型准入的 ``parent_cancel_check`` 回调在底层准入边界生效（不是来源/
    留存上下文——不恢复深研来源/缓存资格）。预算沿既有 ``request_deadline``
    显式传递 min(专项自身预算, 父截止-收尾余量)；不设新配置、新全局池或平行
    写入。不确定证券/财期/时点/口径/来源资格由专项自身流程判定（#123）——
    深研 dims 与独立专项的取数路由不同，不由深研侧组装或贴身份标签。
    返回 {"status": linked|generated|not_generated, "report_id", "created_at", "reason"}。
    """
    from src.core.research_run import current_research, parent_cancel_check

    from src.config import get_config
    from src.patches.eastmoney_patch import request_deadline
    from src.services.stock_code_utils import normalize_code

    from src.storage import get_db

    if run is not None:
        run.check()  # 开始门：停止/预算后不启动专项（冻结路径接管中断报告）
    normalized = normalize_code(str(code or "").strip())
    if not normalized or not normalized.isdigit() or len(normalized) != 6:
        return {"status": "not_generated", "reason": "股票代码不适用于基本面专项"}
    deadline = monotonic() + get_config().fundamentals_report_timeout_seconds
    if run is not None:
        deadline = min(deadline, run.deadline - _DEEP_RUN_CLOSING_RESERVE_SECONDS)
        if deadline <= monotonic():
            return {"status": "not_generated", "reason": "剩余预算优先保留主研收尾，专项未启动"}
    run_token = current_research.set(None)  # 独立身份：专项内非深研 scope
    # 取消/模型准入父检查（仅准入，不是来源/留存上下文，issue #124 复审）：
    # 隔离清了 current_research，底层模型准入边界（concurrency 层 run.check）
    # 看不到父 run；经该回调父取消在准入点生效——第一次响应后父已取消时，
    # 坏 JSON 修复轮等后续模型/工具派发不再发起。
    check_token = parent_cancel_check.set(run.check if run is not None else None)
    deadline_token = request_deadline.set(deadline)
    try:
        result = generate_fundamentals_report(
            normalized, name, force_refresh=force_refresh,
            # 独立身份内不再有 run.check 边界：父取消经窄回调在昂贵阶段前核对
            check=run.check if run is not None else None,
        )
    finally:
        request_deadline.reset(deadline_token)
        parent_cancel_check.reset(check_token)
        current_research.reset(run_token)  # 父上下文恢复
    rid = result.get("report_id")
    if not rid:
        return {"status": "not_generated", "reason": "基本面专项生成或存档失败"}
    record = get_db().get_fundamentals_report(str(rid))
    if record is None:
        # 采纳链接只在记录真实在库时给出：二次查库被并发删除（或记录从未
        # 落库）时不得用空时间照常给链接（issue #124 复审）。
        return {"status": "not_generated", "reason": "专项存档记录已不可用"}
    return {
        "status": "linked" if result.get("status") == "already_exists" else "generated",
        "report_id": str(rid),
        "created_at": str(record.get("created_at") or ""),
    }


def report_markdown(record: Dict[str, Any], markdown: Optional[str] = None) -> str:
    """Read historical files without rewriting them; legacy quality remains unknown.

    ``markdown`` 缺省时自行读取（历史调用兼容）；端点路径读一次真实正文后
    传入，避免同一请求重复读文件。
    """
    if markdown is None:
        try:
            markdown = Path(record["md_path"]).read_text(encoding="utf-8")
        except OSError:
            markdown = ""
    dims = json.loads(record.get("dims_json") or "{}")
    # Re-present old structured snapshots without recomputing or rewriting them.
    snapshot_fields = {
        "business": {"business_model", "main_products", "competitive_position", "vs_market_leader", "narrative", "data_gaps"},
        "sector": {"narrative", "data_gaps"},
        "financial": {"profitability", "growth_quality", "valuation_detail", "narrative", "data_gaps"},
    }
    report_date = re.search(r"(?m)^> 报告日期：(.+?) ｜", markdown)
    if ('<font color="#e03131">' in markdown and report_date
            and all(isinstance(dims.get(key), dict) and fields <= dims[key].keys()
                    for key, fields in snapshot_fields.items())
            and any(dims["business"].get(key) for key in snapshot_fields["business"])):
        markdown = _render_markdown(record["stock_name"], record["stock_code"],
                                    report_date.group(1), dims, record["id"])
    if not (dims.get("financial") or {}).get("data_quality"):
        markdown = "> 财务数据未核验：历史报告没有字段质量证据，不能认定已验证。\n\n" + markdown
    return markdown


def generate_fundamentals_report(
    raw_code: str, raw_name: Optional[str] = None, force_refresh: bool = False,
    check: Optional[Callable[[], None]] = None,
) -> Dict[str, Any]:
    """生成基本面专项报告（经营模式/主营产品/行业地位/龙头与大盘对比 + 财务体检）。

    ``check``：窄的显式取消回调（可选，深研联动传父 ``run.check``）。独立
    调用不传、行为不变；传入时在共享快照返回后（business 模型派发前）与
    写档前各核对一次——父已取消则不派发模型、不写档（ResearchStopped 原样
    上抛，本请求不采纳任何产物）。
    """
    from src.config import get_config
    from src.patches.eastmoney_patch import request_deadline

    deadline = monotonic() + get_config().fundamentals_report_timeout_seconds
    # 外部语境（如深研联动经 request_deadline 传递的父级预算）收紧自身时限；
    # 独立调用无外层 deadline，行为不变。
    outer_deadline = request_deadline.get()
    if outer_deadline is not None:
        deadline = min(deadline, outer_deadline)

    # 归一化：兼容 300260.SZ / SH600519 / 文本中夹代码 等输入（与深度投研 normalize_a_share 同口径）
    from src.services.stock_code_utils import normalize_code

    raw = str(raw_code or "").strip()
    code = normalize_code(raw) if raw else ""
    if not code or not code.isdigit() or len(code) != 6:
        raise ValueError(f"仅支持 A 股 6 位代码：{raw_code}")
    created_at = datetime.now()
    name = (raw_name or "").strip()
    # 名称里夹带代码后缀时剥掉（如"新莱应材 300260.SZ"）
    if name and code in name:
        name = name.replace(code, "").replace(".SZ", "").replace(".SH", "").strip()
    name = name or code

    # 当天已生成过则直接返回已有报告（资格合格且正文可读），避免重复。
    # 已读正文随复用候选带回（单次 I/O），资格确认与成文之间文件被删除
    # 不再触发读取故障（issue #124 复审）。
    existing = None if force_refresh else _same_day_reusable_report(code)
    if existing is not None:
        full, body = existing
        md = report_markdown(full, body)
        return {
            "report_id": full["id"],
            "stock_code": code,
            "stock_name": full.get("stock_name") or name,
            "status": "already_exists",
            "markdown": md,
            "dims": json.loads(full.get("dims_json") or "{}"),
        }

    from src.deep_research_dims.context import build_shared_context

    from data_provider.mx_data_adapter import financial_refresh
    token = financial_refresh.set((code, uuid4().hex) if force_refresh else None)
    try:
        ctx = build_shared_context(code, name, deadline=deadline)
        if check is not None:
            check()  # 快照返回后、business 模型派发前核对父取消（issue #124）
        if name == code and ctx.quote.get("name"):
            name = str(ctx.quote["name"])
            ctx.stock_name = name
        business = _research_dim("business", code, name, deadline=deadline, force_refresh=force_refresh, research=ctx.fundamental.get("research"))
    finally:
        financial_refresh.reset(token)
    dims = {
        "business": business,
        "sector": _rule_dim("sector", code, name, ctx, _position_text(business)),
        "financial": _rule_dim("fundamental", code, name, ctx),
    }
    dims["_data_contract"] = get_config().financial_cache_contract
    if check is not None:
        check()  # 写档前核对父取消：已取消轮次不落任何专项产物（issue #124）
    rid, md = _write_fundamentals_archive(code, name, dims, created_at)
    ok = rid is not None
    return {
        "report_id": rid,
        "stock_code": code, "stock_name": name,
        "status": ("partial" if any(dim.get("status") != "ok" for key, dim in dims.items() if not key.startswith("_")) else "success") if ok else "failed",
        "markdown": md, "dims": dims,
    }


def _pangu_spacing(text: str) -> str:
    """盘古之白：汉字与英文/数字之间补空格（表格行/链接行跳过，防断格式）。"""
    import re

    out_lines = []
    for line in text.split("\n"):
        if line.lstrip().startswith("|") or "](" in line:
            out_lines.append(line)
            continue
        line = re.sub(r"(?<=[\u4e00-\u9fff])(?=[A-Za-z0-9])", " ", line)
        line = re.sub(r"(?<=[A-Za-z0-9%])(?=[\u4e00-\u9fff])", " ", line)
        out_lines.append(line)
    return "\n".join(out_lines)


def _render_markdown(name: str, code: str, as_of: str, dims: Dict[str, Any], report_id: str = "") -> str:
    from jinja2 import Environment, FileSystemLoader
    from functools import partial
    from src.deep_research_dims.render import KEY_ZH_MAP, _format_cn

    env = Environment(
        loader=FileSystemLoader(Path(__file__).parent.parent.parent / "templates"),
        autoescape=False, trim_blocks=True, lstrip_blocks=True,
    )
    env.filters["cn"] = partial(_format_cn, labels={
        **KEY_ZH_MAP, "value": "说明", "industry_rank": "行业地位", "demand_backdrop": "需求背景",
    })
    md = env.get_template("fundamentals_report.j2").render(
        stock_name=name, stock_code=code, as_of=as_of, report_id=report_id,
        business=dims.get("business") or {}, sector=dims.get("sector") or {},
        financial=dims.get("financial") or {},
        degraded_note=_degraded_note,
    )
    return _pangu_spacing(md)


def _degraded_note(dim: Dict[str, Any]) -> str:
    if (dim or {}).get("status") == "degraded":
        return f"> ⚠️ 本节生成不充分：{dim.get('degraded_reason') or '未知原因'}\n\n"
    return ""
