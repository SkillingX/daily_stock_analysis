# -*- coding: utf-8 -*-
"""个股财务分析模块：盈利/成长/财务安全分项评价 + 估值事实呈现（issue #109）。

年报序列专项路由：iFinD 标准 API（C=1 初次披露合并）优先，整组不合格回退
Choice 整组；legacy profile 维持原路径。新报告停发综合健康分与买卖建议，
估值只呈现合格 PE（TTM）/PB、观测日与缺口原因；历史报告原文保留。
完整性判定（``completeness``）同时承载报告状态与同日复用。
"""

from __future__ import annotations

import json
from decimal import Decimal
from uuid import uuid4
import logging
from datetime import datetime
from pathlib import Path
from threading import Lock
from time import monotonic
from typing import Any, Dict, List, Optional

from icontract import ensure, require

logger = logging.getLogger(__name__)

_REPORT_DIR = Path(__file__).parent.parent.parent / "reports" / "financial_analysis"
_ID_PATTERN = "fa_{ts:%Y%m%d%H%M%S}"   # Fix 12: 精确到秒，避免并发冲突

_ANALYSIS_VERSION = 5  # Rebuild prior drafts with corrected financial evidence.
_CORE_ANNUAL_FIELDS = ("revenue", "net_profit", "op_cash_flow", "assets_total", "total_debt")
_EXPECTED_ANNUAL_COUNT = 4  # Full coverage without verified listing evidence of fewer expected.
_CORE_FIELD_LABELS = {
    "revenue": "营收", "net_profit": "归母净利润", "op_cash_flow": "经营现金流净额",
    "assets_total": "总资产", "total_debt": "总负债",
}
_QUARTERLY_PERIOD_LABELS = {"03-31": "一季报", "06-30": "半年报", "09-30": "三季报"}


def get_report_dir() -> Path:
    _REPORT_DIR.mkdir(parents=True, exist_ok=True)
    return _REPORT_DIR


_DEDUP_LOCK = Lock()
_REPORTS_IN_PROGRESS: set[str] = set()


class FinancialReportInProgressError(RuntimeError):
    """A forced refresh cannot return an older report while another run is active."""


def _same_day_dedup_report(code: str) -> Optional[Dict[str, Any]]:
    """当天同代码完整报告复用（issue #109：与生成状态同一完整性判定）。

    复用只接受当前分析版本、当前财务缓存身份与当前专项来源资格对应的
    ``complete`` 报告——来源资格切换（HTTP 开关/凭据/证券资格变化）不误用
    旧报告；部分报告、旧版本报告不命中，普通生成按当前输入重新取数。
    """
    today = datetime.now().date().isoformat()[:10]
    try:
        from src.storage import get_db
        db = get_db()
        rows, _ = db.list_financial_analysis_reports(code, limit=10, offset=0)
        for r in rows:
            created = str(r.get("created_at") or "")
            if created.startswith(today):
                full = db.get_financial_analysis_report(r["id"])
                if full:
                    from src.config import get_config
                    # 第二十四轮：财务分析报告身份过滤用 financial_cache_contract，
                    # 不随 HTTP 日线开关翻转失效。
                    contract = get_config().financial_cache_contract
                    analysis = json.loads(full.get("analysis_json") or "{}")
                    if analysis.get("data_contract", "legacy") != contract:
                        continue
                    if analysis.get("analysis_version") != _ANALYSIS_VERSION:
                        continue
                    # 复用按最小路由资格（expectation）判定，而非实际采用源：
                    # iFinD 有资格但整组失败回退 Choice 的完整报告在同资格下
                    # 可复用；资格切换（HTTP 开关/凭据/证券资格变化）不复用。
                    if analysis.get("annual_routing") != _annual_source_expectation(code):
                        continue
                    if analysis.get("completeness") != "complete":
                        return None
                    return full
    except Exception:  # noqa: BLE001
        pass
    return None


def _try_acquire_dedup_lock(code: str) -> bool:
    """Reserve the stock until this generation finishes, including slow provider calls."""
    with _DEDUP_LOCK:
        if code in _REPORTS_IN_PROGRESS:
            return False
        _REPORTS_IN_PROGRESS.add(code)
        return True


def _release_dedup_lock(code: str) -> None:
    with _DEDUP_LOCK:
        _REPORTS_IN_PROGRESS.discard(code)


def _resolve_unique_id(base: str) -> str:
    from src.storage import get_db
    rid = base
    seq = 1
    while get_db().get_financial_analysis_report(rid) is not None:
        rid = f"{base}_{seq}"
        seq += 1
    return rid


def _band(value: Optional[float], bands: list) -> tuple[Optional[float], str]:
    from src.deep_research_dims.fundamental_dim import _band
    return _band(value, bands)


# -------------------------------------------------------------------
# Fix 1: 从 AkShare 财务指标表兜底取毛利率（Fuyao 年报序列无此字段）
# -------------------------------------------------------------------
def _fetch_gross_margin_akshare(code: str, years: list[int]) -> dict[int, float]:
    """返回 {年份: 毛利率}，失败返回空 dict。"""
    try:
        import akshare as ak
        df = ak.stock_financial_analysis_indicator(symbol=code, start_year=str(years[-1]))
        if df is None or df.empty:
            return {}
        col_map = {c: c for c in df.columns}
        gm_col = next((c for c in df.columns if "销售毛利率" in c), None)
        if gm_col is None:
            return {}
        result: dict[int, float] = {}
        for _, row in df.iterrows():
            date_val = row.get("日期", "")
            if not date_val:
                continue
            yr = int(str(date_val)[:4])
            val = row.get(gm_col)
            if val is not None and not (isinstance(val, float) and str(val) == "nan"):
                result[yr] = float(val)
        return result
    except Exception:  # noqa: BLE001
        return {}


@require(
    lambda series: isinstance(series, dict),
    "series must be a dict",
)
@require(
    lambda fund: isinstance(fund, dict),
    "fund must be a dict",
)
@ensure(
    lambda result: (
        isinstance(result, dict)
        and {"dims", "health_score", "gaps", "years", "valuation",
             "completeness", "annual_source"}.issubset(result.keys())
    ),
    "_score_dims must return the documented dict contract",
)
@ensure(
    lambda result: result["completeness"] in ("complete", "partial"),
    "completeness must be complete or partial",
)
@ensure(
    lambda result: result["health_score"] is None,
    "v3 reports no longer emit a composite health score (issue #109)",
)
@ensure(
    lambda series, quarterly, result: result["completeness"] != "complete" or (
        _annuals_completeness(series)["completeness"] == "complete"
        and _quarterly_core_complete(quarterly)
    ),
    "完整报告必须同时具备年报覆盖和季报核心比较证据",
)
def _score_dims(series: Dict[str, Any], fund: Dict[str, Any],
                quarterly: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """四维度分档打分（多年序列优先，AkShare 兜底毛利率；季报仅做变化解读）。

    完整性按年报和已核实季报的核心金额及适用比较期判定。
    """
    years_data: list[Dict[str, Any]] = series.get("years") or []
    latest = years_data[0] if years_data else {}
    prev = years_data[1] if len(years_data) > 1 else {}
    no_expected_years = bool(series.get("no_expected_years"))
    gaps: list[str] = list(series.get("errors") or [])
    evidence = _annuals_completeness(series)
    if not evidence["covered"]:
        gaps.append("年度财报覆盖不完整")
    elif not evidence["core_ok"]:
        gaps.append("年报核心金额存在缺口")
    # 未取得年度期如实呈现实际失败语义（未知类含披露空白/占位/回显矛盾，
    # 不宣称确定未披露，issue #109 复审）。
    for m in ([] if no_expected_years else _annual_missing_from_series(series)):
        year_label = str(m.get("period") or "")[:4]
        gaps.append(f"{year_label} 年报未取得（{m.get('reason')}）")
    # 季报缺口与统一完整性（issue #110）：与年报同一判定家族，一个结论。
    gaps.extend(_quarterly_gap_lines(quarterly))
    completeness = (
        "complete"
        if evidence["completeness"] == "complete" and _quarterly_core_complete(quarterly)
        else "partial"
    )
    from src.config import get_config
    if get_config().data_source_profile == "choice":
        from data_provider.choice_adapter import AnnualReport
        # Choice 记录经 AnnualReport 规范化（缓存恢复语义不变）；专项 iFinD
        # 年报记录已是最终形态（解析层产出），不进 Choice 模型（source 断言
        # 不匹配），保持记录原样（#109）。
        years_data = [
            AnnualReport.from_record(row).as_record() if row.get("source") == "choice" else dict(row)
            for row in years_data
        ]
        latest = years_data[0] if years_data else {}
        prev = years_data[1] if len(years_data) > 1 else {}
    if not years_data and not no_expected_years:
        gaps.append("年度财报缺失")

    # ---- Fix 1: gross_margin fallback ----
    gm_v = latest.get("gross_margin")
    if gm_v is None and years_data and get_config().data_source_profile != "choice":
        # 用 AkShare 财务指标表兜底
        avail_years: list[int] = [int(y.get("year", 0)) for y in years_data if y.get("year")]
        code_for_ak = latest.get("code") or ""
        if avail_years and code_for_ak:
            ak_gm = _fetch_gross_margin_akshare(code_for_ak, avail_years)
            gm_for_year = ak_gm.get(latest.get("year"))  # type: ignore[arg-type]
            if gm_for_year is not None:
                gm_v = gm_for_year
                # 把兜底的毛利率回填到 years_data[0] 供模板渲染
                years_data[0]["gross_margin"] = gm_v

    # ---- 盈利质量 ----
    roe_v = latest.get("roe")
    roe_score, roe_label = _band(
        roe_v, [(20, 85.0, "优秀"), (15, 75.0, "良好"), (10, 60.0, "一般"), (0, 45.0, "偏弱"), (-100, 30.0, "亏损侵蚀")]
    )
    gm_score, gm_label = _band(
        gm_v, [(50, 82.0, "高毛利"), (30, 65.0, "中高"), (15, 50.0, "中等"), (0, 40.0, "低毛利")]
    ) if gm_v is not None else (None, "数据缺失")

    # ---- Fix 4: 盈利质量标签清晰 ----
    roe_disp = f"{roe_v:.2f}%" if roe_v is not None else "缺失"
    gm_disp = f"{gm_v:.1f}%" if gm_v is not None else "缺失"
    profitability_label = f"ROE {roe_label}({roe_disp}) / 毛利率 {gm_label}({gm_disp})"

    # ---- 成长质量 ----
    rev_yoy = None
    np_yoy = None
    adjacent = not years_data or not prev or int(latest.get("year", 0))-int(prev.get("year", 0)) == 1
    compatible = all(latest.get(key) == prev.get(key) for key in ("currency", "statement_scope", "adjustment"))
    if adjacent and compatible:
        rev_yoy = _percentage_change(latest.get("revenue"), prev.get("revenue"))
        np_yoy = _percentage_change(latest.get("net_profit"), prev.get("net_profit"))
    scissors = round(np_yoy - rev_yoy, 2) if rev_yoy is not None and np_yoy is not None else None

    growth_score = None
    if rev_yoy is not None and np_yoy is not None:
        base = 60.0
        base += 10 if rev_yoy >= 10 else 5 if rev_yoy >= 0 else -10
        base += 10 if np_yoy >= 15 else 5 if np_yoy >= 0 else -15
        if scissors is not None and scissors < -10:
            base -= 10  # 增收不增利
        # Fix 7: 营收净利双降 → 降分
        if rev_yoy < 0 and np_yoy < 0:
            base -= 10   # 双降警示
        growth_score = max(0.0, min(100.0, base))

    if roe_v is None:
        gaps.append("加权 ROE")
    if gm_v is None:
        gaps.append("毛利率缺失或不适用")
    if rev_yoy is None:
        gaps.append("营收增速（需至少两期年报）")
    if np_yoy is None:
        gaps.append("净利增速")

    # ---- Fix 2+3: 安全维度 ----
    debt_v = latest.get("debt_ratio")
    if debt_v is None:
        total_debt = latest.get("total_debt")
        total_assets = latest.get("assets_total")
        if total_debt is not None and total_assets:
            debt_v = float(round(Decimal(str(total_debt))/Decimal(str(total_assets))*100, 2))
    debt_score, debt_label = _band(
        debt_v, [(100, 30.0, "高杠杆"), (60, 50.0, "偏高"), (30, 70.0, "适中"), (0, 80.0, "低杠杆")]
    ) if debt_v is not None else (None, "数据缺失")

    ocf = latest.get("act_cash_flow_net")
    if ocf is None:
        ocf = latest.get("op_cash_flow")
    if ocf is None:
        for k in ("operating_cash_flow", "cash_flow_from_operations", "net_op_cash_flow"):
            ocf = latest.get(k)
            if ocf is not None:
                break
    np_ = latest.get("net_profit")
    # Fix 3: cash_quality 保留 2 位小数
    cash_quality = float(round(Decimal(str(ocf))/Decimal(str(np_)), 2)) if ocf is not None and np_ is not None and np_ > 0 else None

    # 毛利率趋势在 service 预计算（模板行内输出，规避 trim_blocks 拼接）：
    # 必须年份相邻（差 1）且**字段级**证据可比——两条记录的
    # ``field_meta.gross_margin`` 均含已知且一致的口径（statement_scope/
    # adjustment）；任一侧缺失/口径未知/不一致 → 用现有「无相邻可比期，
    # 不比较」（不算合成毛利率，行级口径不可替代字段证据）。
    gm_trend_note = "无相邻可比期，不比较"
    if (len(years_data) >= 2 and years_data[0].get("gross_margin") is not None
            and years_data[1].get("gross_margin") is not None
            and int(years_data[0].get("year") or 0) - int(years_data[1].get("year") or 0) == 1):
        latest_meta = (years_data[0].get("field_meta") or {}).get("gross_margin") or {}
        prev_meta = (years_data[1].get("field_meta") or {}).get("gross_margin") or {}
        field_comparable = all(
            meta.get("statement_scope") and meta.get("adjustment")
            for meta in (latest_meta, prev_meta)
        ) and (latest_meta.get("statement_scope") == prev_meta.get("statement_scope")
               and latest_meta.get("adjustment") == prev_meta.get("adjustment"))
        if field_comparable:
            prev_gm = float(years_data[1]["gross_margin"])
            latest_gm = float(years_data[0]["gross_margin"])
            direction = ("↑ 较上期改善" if latest_gm > prev_gm
                         else "↓ 较上期下滑" if latest_gm < prev_gm else "→ 持平")
            gm_trend_note = f"{direction}（最新一年 vs 上一相邻年度）"

    # Fix 2: safety.label 只描述债务水位，ocf 单独出
    safety_label = f"资产负债率 {debt_label}"
    if debt_v is not None:
        safety_label += f"（{debt_v:.1f}%）"

    if debt_v is None:
        gaps.append("资产负债率")
    if ocf is None:
        gaps.append("经营现金流")

    # ---- 估值（#109：事实呈现，不做分档打分或贵贱评级）----
    # 每字段只消费一次 ``financial_field_quality``，合格值直接从 quality 读取
    # （``eligible_financial_value`` 本身即委托同一 quality，不重复解析）；
    # 观测日经既有 ``normalize_report_period`` 归一化：只接受 canonical 日期
    # 与真实时间戳（ISO 日期/时间戳、YYYYMMDD），占位符、不可解析、财期
    # 标签（annual/YTD 报告期字符串，basis 非 unknown）与未来日期一律按缺
    # 失处理，不代用报告期或其他 multiple 的日期，字段各自独立；显示需要
    # 实际观测日——日期缺失按该字段缺口处理；有日期的合格负 TTM PE 标
    # 不适用（PE=0 是合格数值，不从 0 或单期亏损推断）；「不适用」不进通
    # 用缺失 gaps（只有真缺口进）；估值缺口在估值节说明，不参与完整性判定。
    from datetime import date as _date
    from data_provider.cross_source_validator import normalize_report_period
    from src.deep_research_dims.fundamental_dim import financial_field_quality
    snap = fund or {}
    pe_quality = financial_field_quality(snap, "pe_ratio")
    pb_quality = financial_field_quality(snap, "pb_ratio")
    pe_ttm = (pe_quality.reading.value
              if pe_quality.rule_eligible and pe_quality.reading is not None else None)
    pb = (pb_quality.reading.value
          if pb_quality.rule_eligible and pb_quality.reading is not None else None)

    def _reading_observed_at(quality: Any) -> Optional[str]:
        """实际有效观测日：canonical 日期/真实时间戳；占位、不可解析、财期
        标签与未来日期按缺失（不代用报告期，不伪装引用）。"""
        reading = quality.reading if quality.rule_eligible else None
        observed = getattr(reading, "observed_at", None) if reading is not None else None
        if not observed:
            return None
        normalized, basis = normalize_report_period(observed)
        if normalized is None or basis != "unknown":
            return None
        if _date.fromisoformat(normalized) > _date.today():
            return None
        return normalized

    pe_observed_at = _reading_observed_at(pe_quality)
    pb_observed_at = _reading_observed_at(pb_quality)
    valuation_notes: list[str] = []
    pe_disp: Optional[str] = None
    pe_state = "gap"  # ok=合格展示 / na=有日期负值不适用 / gap=真缺口
    existing_ttm = _quarterly_ttm_profit(quarterly)
    if pe_ttm is not None and pe_ttm < 0 and pe_observed_at:
        pe_state = "na"
        valuation_notes.append(f"PE（TTM）为负：最近十二个月亏损，市盈率不适用（观测 {pe_observed_at}）")
    elif existing_ttm is not None and existing_ttm < 0 and quarterly:
        pe_state = "na"
        period_end = quarterly["locked"]["period"]
        valuation_notes.append(
            f"截至 {period_end}，同口径滚动十二个月归母净利润为 {existing_ttm:,.2f} 元，市盈率不适用"
            "（本期累计＋上年全年−上年同期累计）"
        )
    elif pe_ttm is not None and pe_observed_at:
        pe_state = "ok"
        pe_disp = f"{pe_ttm:.2f}"
    elif pe_ttm is not None:
        valuation_notes.append("PE 缺口：读数缺少有效观测日，不得引用")
    else:
        valuation_notes.append("PE（TTM）缺失或不可用于规则")
    pb_disp: Optional[str] = None
    pb_state = "gap"
    if pb is not None and pb_observed_at:
        pb_state = "ok"
        # Fix 5: PB 保留 2 位小数
        pb_disp = f"{pb:.2f}"
    elif pb is not None:
        valuation_notes.append("PB 缺口：读数缺少有效观测日，不得引用")
    else:
        valuation_notes.append("PB 缺失或不可用于规则")
    if pe_state == "gap" or pb_state == "gap":
        gaps.extend(snap.get("errors") or [])
        gaps.extend(label for state, label in ((pe_state, "PE 缺失或不可用于规则"),
                                               (pb_state, "PB 缺失或不可用于规则"))
                    if state == "gap")

    # 行状态真值表（summary/detail/gaps 同一状态）：ok=合格展示、na=有日期
    # 负 PE 不适用（不进缺失 gaps）、gap=真缺口（进 gaps）。总览直接拼接
    # 两个状态标签；两项均真缺口用原句。
    pe_label = (f"PE(TTM) {pe_disp}" if pe_state == "ok"
                else "PE 不适用" if pe_state == "na" else "PE 缺口")
    pb_label = f"PB {pb_disp}" if pb_state == "ok" else "PB 缺口"
    if pe_state == "gap" and pb_state == "gap":
        valuation_summary = "估值数据缺失"
    else:
        valuation_summary = f"{pe_label} ｜ {pb_label}"
    valuation_note = "；".join(valuation_notes) or None

    # ---- 综合 ----
    dims = {
        "profitability": {
            "score": round((roe_score + (gm_score or 0)) / 2, 1) if roe_score is not None and gm_score is not None
                      else (roe_score or gm_score or None),
            "label": profitability_label,
        },
        "growth": {
            "score": growth_score,
            "label": (f"剪刀差 {scissors:+.2f}%" if scissors is not None
                      else "增速数据不足"),
        },
        "safety": {
            "score": debt_score,
            "label": safety_label,
        },
        "valuation": {
            "score": None,
            "label": valuation_summary,
        },
    }

    # Fix: 预格式化增长率，避免在模板里用 |format() 与 % 格式化冲突
    rev_yoy_fmt = f"{rev_yoy:+.2f}" if rev_yoy is not None else None
    np_yoy_fmt = f"{np_yoy:+.2f}" if np_yoy is not None else None
    scissors_fmt = f"{scissors:+.2f}" if scissors is not None else None

    snapshot = {field: financial_field_quality(snap, field).model_dump(mode="json") for field in ("revenue", "net_profit", "roe", "gross_margin", "revenue_yoy", "net_profit_yoy")} if snap.get("cross_validation") else {}
    verification_errors = list(dict.fromkeys(error for field in snapshot.values() for error in field["source_errors"]))

    return {
        "dims": dims,
        # issue #109：新版本停发综合健康分（兼容字段保留为 None）；历史
        # 报告原文与原有分数不动。
        "health_score": None,
        "gaps": list(dict.fromkeys(gaps))[:20],
        # issue #110：最新已披露季报对比视图（模板与 API 消费；无锁定为 None）。
        "quarterly": _quarterly_view(quarterly),
        "financial_snapshot": snapshot,
        "verification_errors": verification_errors,
        "analysis_version": _ANALYSIS_VERSION,
        "data_contract": get_config().financial_cache_contract,
        "completeness": completeness,
        "annual_source": series.get("annual_source"),
        "annual_routing": series.get("annual_routing"),
        "annual_fallback_reason": series.get("annual_fallback_reason"),
        "listed_at": series.get("listed_at") or (quarterly or {}).get("listed_at"),
        "no_expected_years": no_expected_years,
        "years": years_data,
        "rev_yoy": float(rev_yoy) if rev_yoy is not None else None,
        "rev_yoy_fmt": rev_yoy_fmt,
        "np_yoy": float(np_yoy) if np_yoy is not None else None,
        "np_yoy_fmt": np_yoy_fmt,
        "scissors": float(scissors) if scissors is not None else None,
        "scissors_fmt": scissors_fmt,
        "cash_quality": cash_quality,
        "gm_trend_note": gm_trend_note,
        "ocf": ocf,
        "np": np_,
        "valuation": {
            "pe_ttm": pe_ttm,
            "pe_disp": pe_disp,
            "pb": pb,
            "pb_disp": pb_disp,
            "summary": valuation_summary,
            "score": None,
            # 结构化估值证据：合格负 PE 的实际日期保留在 observed_at（倍数
            # 行展示由 pe_disp 控制，不会误配）；无实际日期的倍数只呈现缺口
            # （原始共享快照仍留作证据，不在投影中伪装可展示）。
            "observed_at": pe_observed_at,
            "pb_observed_at": pb_observed_at,
            "note": valuation_note,
        },
    }


def _annual_source_expectation(code: str) -> str:
    """专项年报来源资格（单一判定：路由、缓存身份与同日复用共用，#109）。

    legacy profile 维持 ``legacy``；Choice profile 下仅当标准 API 全资格
    （choice + 开关 + 有效凭据与超时 + 证券资格）时为 ``ifind``，否则
    ``choice``。深研执行上下文门（``http_financial_participation_active``）
    不参与本判定——专项出站条件按 #108 出站范围定义，深研路径不受影响。
    """
    from src.config import get_config
    if get_config().data_source_profile != "choice":
        return "legacy"
    from data_provider.ifind_http_daily_adapter import http_qualified_identity, ifind_http_daily_enabled
    if ifind_http_daily_enabled() and http_qualified_identity(code) is not None:
        return "ifind"
    return "choice"


def _fetch_annual_series(code: str, limit: int = 4) -> Dict[str, Any]:
    """专项年报序列路由（#109）：iFinD 标准 API 优先，Choice 整组回退。

    - ``ifind``：标准 API 四年序列（C=1 初次披露合并）。不设独立数据缓存：
      ``generate_report`` 取数前总是设置 ``financial_refresh``（新报告需要
      当前输入），独立缓存会被正常入口绕过成死层；频控由同日报告复用承载，
      Choice 整组缓存语义保持原样；
    - 标准 API 不参与或整组无合格核心金额（``SourceReadError``/传输失败）
      → 现有 Choice 年报整组路径（含既有缓存语义），记录脱敏回退原因；
      用户取消（``ResearchStopped``，``TimeoutError`` 子类）穿透传播，不
      触发回退；
    - 整段取数共用同一个绝对截止：iFinD 与 Choice 回退都受它约束（Choice
      路径经 ``request_deadline`` 外层取 min，不另开完整 stage 预算）；
    - ``annual_routing`` 保存最小路由资格（expectation），``annual_source``
      保存实际采用源：同资格下整组失败回退 Choice 的完整报告可复用，资格
      切换不复用；
    - ``legacy``：``fetch_fuyao_financial_series`` 原路径，行为不变。
    """
    from src.config import get_config
    profile = get_config().data_source_profile
    if profile != "choice":
        from src.deep_research_dims.context import fetch_fuyao_financial_series
        series = fetch_fuyao_financial_series(code, limit, project_balances=True)
        series["annual_source"] = "legacy"
        series["annual_routing"] = "legacy"
        return series
    expectation = _annual_source_expectation(code)
    if expectation == "ifind":
        from src.core.research_run import ResearchStopped
        from data_provider.base import DataFetchError
        from data_provider.cross_source_validator import SourceReadError
        from data_provider.ifind_http_daily_adapter import ifind_http_annual_series
        from src.patches.eastmoney_patch import request_deadline
        deadline = monotonic() + get_config().fundamental_stage_timeout_seconds
        outer = request_deadline.get()
        if outer is not None:
            deadline = min(deadline, outer)
        deadline_token = request_deadline.set(deadline)
        try:
            try:
                series = ifind_http_annual_series(code, limit, deadline=deadline)
            except ResearchStopped:
                raise
            except (SourceReadError, DataFetchError, TimeoutError) as exc:
                from src.services.run_diagnostics import sanitize_diagnostic_text
                reason = (
                    sanitize_diagnostic_text(f"{type(exc).__name__}: {exc}", max_length=200)
                    or type(exc).__name__
                )
                logger.warning("[FinAnalysis] iFinD 年报整组不可用，回退 Choice：%s", reason)
                fallback = _choice_annual_series(code, limit)
                fallback["annual_fallback_reason"] = reason
                fallback["annual_routing"] = expectation
                return fallback
            if series.get("status") == "pre_listing":
                fallback = _choice_annual_series(code, limit)
                fallback["annual_routing"] = expectation
                fallback["annual_fallback_reason"] = "上市前常规披露窗口已结束，iFinD 无实际披露日"
                fallback["listed_at"] = series["listed_at"]
                fallback["no_expected_years"] = not bool(fallback.get("years"))
                if fallback["no_expected_years"]:
                    fallback["annual_source"] = None
                return fallback
            series["annual_source"] = "ifind"
            series["annual_routing"] = expectation
            return series
        finally:
            request_deadline.reset(deadline_token)
    return _choice_annual_series(code, limit)


def _choice_annual_series(code: str, limit: int) -> Dict[str, Any]:
    """现有 Choice 年报整组路径（缓存/强刷语义不变，issue #109 回退与关闭态）。"""
    from src.deep_research_dims.context import fetch_fuyao_financial_series
    series = fetch_fuyao_financial_series(code, limit)
    series["annual_source"] = "choice"
    series["annual_routing"] = "choice"
    return series


def _fetch_quarterly_current(code: str, *, listed_at: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """专项季报路由（#110）：iFinD 标准 API 优先锁定，MCP 合格补缺/承载。

    - 仅 choice profile 出站；通道选择（标准 API 是否参与、MCP 是否可用）
      由 ``ifind_http_quarterly_current`` 单一判定——标准 API 不参与或整体
      不可用时，已启用且有资格的 MCP 对同一候选期仍可证实披露并补数
      （#108/#110 边界），两渠道均不可用返回零出站缺口；
    - 数据缺失/供应商失败返回结构化缺口（年报保留、报告可保存），资格/凭
      据类硬失败按脱敏原因入缺口，取消（``ResearchStopped``）穿透；
    - 与年报序列共用同一预算模式（阶段预算 + 外层 min），不另开配置。
    """
    from src.config import get_config
    config = get_config()
    if config.data_source_profile != "choice":
        return None
    from data_provider.base import DataFetchError
    from data_provider.cross_source_validator import SourceReadError
    from data_provider.ifind_http_daily_adapter import ifind_http_quarterly_current
    from src.core.research_run import ResearchStopped
    from src.patches.eastmoney_patch import request_deadline
    deadline = monotonic() + config.fundamental_stage_timeout_seconds
    outer = request_deadline.get()
    if outer is not None:
        deadline = min(deadline, outer)
    try:
        return ifind_http_quarterly_current(
            code, deadline=deadline,
            mcp_endpoint=config.ifind_mcp_endpoint, mcp_token=config.ifind_mcp_token,
            mcp_timeout=float(getattr(config, "ifind_mcp_timeout_seconds", 0.0) or 0.0),
            listed_at=listed_at,
        )
    except ResearchStopped:
        raise
    except (SourceReadError, DataFetchError, TimeoutError) as exc:
        from src.services.run_diagnostics import sanitize_diagnostic_text
        reason = (
            sanitize_diagnostic_text(f"{type(exc).__name__}: {exc}", max_length=200)
            or type(exc).__name__
        )
        logger.warning("[FinAnalysis] 季报取数不可用：%s", reason)
        return {
            "locked": None, "prior_ytd": None, "prior_year_end": None,
            "prior_ytd_period": None, "prior_year_end_period": None,
            "latest_unconfirmed": False, "unconfirmed": [], "missing": [],
            "mcp_filled": [], "cross_checked": [], "errors": [reason],
            "read_channel": None, "status": "absent", "source": "ifind_http",
            "as_of": datetime.now().isoformat(timespec="seconds"),
        }


def _quarterly_core_complete(quarterly: Optional[Dict[str, Any]]) -> bool:
    """核对所展示季报的核心金额和适用比较期。"""
    if quarterly is None:
        return False
    locked = quarterly.get("locked") or {}
    prior = quarterly.get("prior_ytd") or {}
    year_end = quarterly.get("prior_year_end") or {}
    absent_before_listing = {
        entry["period"] for entry in quarterly.get("missing", []) if entry["reason"] == "pre_listing"
    }
    return (
        all(locked.get(field) is not None for field in _CORE_ANNUAL_FIELDS)
        and (quarterly.get("prior_ytd_period") in absent_before_listing
             or all(prior.get(field) is not None for field in ("revenue", "net_profit", "op_cash_flow")))
        and (quarterly.get("prior_year_end_period") in absent_before_listing
             or all(year_end.get(field) is not None for field in ("assets_total", "total_debt")))
    )


@ensure(lambda result: result is None or result.is_finite())
def _quarterly_ttm_profit(quarterly: Optional[Dict[str, Any]]) -> Optional[Decimal]:
    """Use only the three already qualified, compatible quarterly profit inputs."""
    if not quarterly or quarterly.get("latest_unconfirmed"):
        return None
    amounts: list[Decimal] = []
    for slot, basis in (("locked", "YTD"), ("prior_year_end", "annual"), ("prior_ytd", "YTD")):
        record = quarterly.get(slot) or {}
        reading = (record.get("field_meta") or {}).get("net_profit") or {}
        if (
            reading.get("value") is None
            or reading.get("period_basis") != basis
            or reading.get("statement_scope") != "consolidated"
            or reading.get("adjustment") != "restated"
            or reading.get("currency") != "CNY"
        ):
            return None
        amounts.append(Decimal(str(reading["value"])))
    current_ytd, prior_annual, prior_ytd = amounts
    return current_ytd + prior_annual - prior_ytd


def _quarterly_gap_lines(quarterly: Optional[Dict[str, Any]]) -> List[str]:
    """季报缺口的统一证据文案（与年报未取得期同一呈现纪律：实际失败语义）。"""
    if quarterly is None:
        return ["最新季报未取得（标准 API 未参与）"]
    lines: List[str] = []
    locked = quarterly.get("locked")
    if locked is None:
        if "standard_api_not_participating" in (quarterly.get("errors") or []):
            return ["最新季报未取得（标准 API 未参与）"]
        errors = quarterly.get("errors") or []
        reasons = [
            f"{entry.get('period')} {entry.get('reason')}"
            for entry in (quarterly.get("unconfirmed") or [])[:2]
        ] or [str(errors[0])[:80] if errors else "unknown"]
        lines.append(f"最新季报未取得（{reasons[0]}）")
        return lines
    if not all(locked.get(field) is not None for field in _CORE_ANNUAL_FIELDS):
        missing = [
            _CORE_FIELD_LABELS[field] for field in _CORE_ANNUAL_FIELDS
            if locked.get(field) is None
        ]
        lines.append(f"季报核心金额存在缺口（{'、'.join(missing)}）")
    prior_ytd_period = quarterly.get("prior_ytd_period")
    prior_ye_period = quarterly.get("prior_year_end_period")
    for entry in quarterly.get("missing") or []:
        if entry.get("reason") == "pre_listing":
            continue
        # HTTP 失败但比较期已由合格候选（MCP 补缺）补回：失败为渠道历史，
        # 不再作缺口呈现（渠道证据见 mcp_filled）；记录仍缺失才如实列缺口。
        if entry.get("period") == prior_ytd_period and quarterly.get("prior_ytd") is not None:
            continue
        if entry.get("period") == prior_ye_period and quarterly.get("prior_year_end") is not None:
            continue
        label = (
            "上年同期" if entry.get("period") == prior_ytd_period else "上年末"
        )
        lines.append(f"{label}（{entry.get('period')}）未取得（{entry.get('reason')}）")
    prior = quarterly.get("prior_ytd") or {}
    if quarterly.get("prior_ytd") is not None and any(
        prior.get(field) is None for field in ("revenue", "net_profit", "op_cash_flow")
    ):
        lines.append("上年同期累计金额缺值，同比不可比（保留本期合格数值）")
    year_end = quarterly.get("prior_year_end") or {}
    if quarterly.get("prior_year_end") is not None and (
        year_end.get("assets_total") is None or year_end.get("total_debt") is None
    ):
        lines.append("上年末余额缺值，期末比较不可比（保留本期合格数值）")
    return lines


def _fmt_amount(value: Optional[float]) -> Optional[str]:
    """原值金额展示（元，千分位）：季报表逐分呈现公告口径。"""
    if value is None:
        return None
    return f"{float(value):,.2f} 元"


@ensure(
    lambda current, previous, result: (result is None) == (current is None or previous in (None, 0))
)
def _percentage_change(current: Optional[float], previous: Optional[float]) -> Optional[Decimal]:
    if current is None or previous in (None, 0):
        return None
    prior = Decimal(str(previous))
    return round((Decimal(str(current)) - prior) / abs(prior) * 100, 2)


def _quarterly_view(quarterly: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """季报对比视图（service 预计算，模板行内直出；#110 验收呈现）。"""
    if not quarterly or not (locked := quarterly.get("locked")):
        return None
    prior = quarterly.get("prior_ytd") or {}
    year_end = quarterly.get("prior_year_end") or {}
    label = _QUARTERLY_PERIOD_LABELS.get(locked.get("period", "")[5:], "季报")
    notes: List[str] = []

    def flow_row(item: str, current: Optional[float], previous: Optional[float],
                 *, direction: bool) -> Dict[str, Any]:
        change: Optional[str] = None
        if current is not None and previous is not None:
            if previous == 0:
                change = "上年同期为零，同比不适用"
            elif direction and (current < 0 < previous or previous < 0 < current):
                change = "由盈转亏" if previous > 0 else "由亏转盈"
            else:
                yoy = _percentage_change(current, previous)
                change = f"{yoy:+.2f}%"
        return {"item": item, "current": _fmt_amount(current),
                "comparison": _fmt_amount(previous), "change": change}

    rows = [
        flow_row("营业收入（累计）", locked.get("revenue"), prior.get("revenue"), direction=False),
        flow_row("归母净利润（累计）", locked.get("net_profit"), prior.get("net_profit"), direction=True),
        flow_row("经营活动现金流净额（累计）", locked.get("op_cash_flow"),
                 prior.get("op_cash_flow"), direction=False),
    ]
    inapplicable = {
        entry["period"] for entry in quarterly.get("missing", []) if entry["reason"] == "pre_listing"
    }
    if quarterly.get("prior_ytd_period") not in inapplicable and any(
        prior.get(field) is None for field in ("revenue", "net_profit", "op_cash_flow")
    ):
        notes.append("上年同期数据未取得，相关同比不可比，保留本期合格数值。")
    # 毛利率：本期与上年同期均按同口径（营收−营业成本）计算才比较；
    # 任一侧缺值/口径证据缺失 → 展示已有单期或破折号，不合成。
    cur_gm = locked.get("gross_margin")
    prev_gm = prior.get("gross_margin")
    cur_basis = locked.get("gross_margin_basis") or {}
    prev_basis = prior.get("gross_margin_basis") or {}
    gm_comparable = bool(
        cur_basis and prev_basis
        and cur_basis.get("statement_scope") == prev_basis.get("statement_scope")
        and cur_basis.get("adjustment") == prev_basis.get("adjustment")
    )
    gm_change: Optional[str] = None
    if cur_gm is not None and prev_gm is not None and gm_comparable:
        gm_change = f"{float(round(Decimal(str(cur_gm)) - Decimal(str(prev_gm)), 2)):+.2f} 个百分点"
    rows.append({
        "item": "毛利率（同口径：营收−营业成本）",
        "current": f"{float(cur_gm):.2f}%" if cur_gm is not None else None,
        "comparison": f"{float(prev_gm):.2f}%" if prev_gm is not None else None,
        "change": gm_change,
    })
    if cur_gm is None:
        notes.append("毛利率缺项：营业成本缺值或不适用（不补零不推算）。")
    for item, field in (
        ("总资产（期末 vs 上年末）", "assets_total"),
        ("总负债（期末 vs 上年末）", "total_debt"),
    ):
        current, previous = locked.get(field), year_end.get(field)
        pct = _percentage_change(current, previous)
        change = f"{pct:+.2f}%" if pct is not None else None
        rows.append({"item": item, "current": _fmt_amount(current),
                     "comparison": _fmt_amount(previous), "change": change})
    cur_ratio = locked.get("debt_ratio")
    prev_ratio = year_end.get("debt_ratio")
    ratio_change: Optional[str] = None
    if cur_ratio is not None and prev_ratio is not None:
        ratio_change = f"{float(round(Decimal(str(cur_ratio)) - Decimal(str(prev_ratio)), 2)):+.2f} 个百分点"
    rows.append({
        "item": "资产负债率（期末 vs 上年末，同口径）",
        "current": f"{float(cur_ratio):.2f}%" if cur_ratio is not None else None,
        "comparison": f"{float(prev_ratio):.2f}%" if prev_ratio is not None else None,
        "change": ratio_change,
    })
    if quarterly.get("prior_year_end_period") not in inapplicable and any(
        year_end.get(field) is None for field in ("assets_total", "total_debt")
    ):
        notes.append("上年末数据未取得，期末比较不可比，保留本期合格数值。")
    for period in sorted(inapplicable):
        notes.append(f"{period} 报告的常规披露窗口结束时尚未上市（上市日 {quarterly['listed_at']}），未采用该期数据。")
    # 期次与字段级证据（issue #110 修订）：从合格 slot 记录的字段元数据
    # 派生真实渠道与披露日；比较值仅来自合格 slot 数据。
    slot_evidence: List[Dict[str, Any]] = []
    field_evidence: List[Dict[str, Any]] = []
    for role, record in (
        ("locked", locked), ("prior_ytd", quarterly.get("prior_ytd")),
        ("prior_year_end", quarterly.get("prior_year_end")),
    ):
        if record is None:
            continue
        metas = record.get("field_meta") or {}
        slot_evidence.append({
            "role": role,
            "period": record.get("period"),
            "channel": record["read_channel"],
            "disclosed_at": record.get("disclosure_date"),
            "fallback_reason": record.get("fallback_reason"),
        })
        for field, meta in metas.items():
            if meta.get("channel"):
                field_evidence.append({
                    "slot": role, "field": field, "channel": meta["channel"],
                    "period": meta.get("period"), "unit": meta.get("unit"),
                    "period_basis": meta.get("period_basis"), "currency": meta.get("currency"),
                    "value": meta.get("value"),
                    "statement_scope": meta.get("statement_scope"),
                    "adjustment": meta.get("adjustment"),
                    "disclosed_at": meta.get("disclosed_at"),
                    "raw_indicator": meta.get("raw_indicator"),
                })
    return {
        "period": locked.get("period"),
        "label": f"{str(locked.get('period', ''))[:4]}年{label}",
        "disclosed_at": locked.get("disclosure_date"),
        "period_basis": locked.get("period_basis"),
        "statement_scope": locked.get("statement_scope"),
        "adjustment": locked.get("adjustment"),
        "read_channel": quarterly.get("read_channel"),
        "rows": rows,
        "slots": slot_evidence,
        "field_evidence": field_evidence,
        "notes": notes,
        "mcp_filled": list(quarterly.get("mcp_filled") or []),
        "cross_checked": list(quarterly.get("cross_checked") or []),
    }


def _annual_missing_from_series(series: Dict[str, Any]) -> List[Dict[str, str]]:
    """未取得年度期的统一证据（iFinD 结构化 missing；Choice 从 errors 提取）。

    Choice 年度级失败形态为 ``choice:{YYYY-12-31}:{reason}``（字段级错误
    含第二个冒号，不在此列）；两条路径的 ``missing`` 语义一致：实际请求
    过且未取得合格年度记录的期。
    """
    missing = [dict(m) for m in (series.get("missing") or [])]
    if not missing:
        for entry in series.get("errors") or []:
            parts = str(entry).split(":")
            if len(parts) == 3 and parts[0] == "choice" and parts[1].endswith("-12-31"):
                missing.append({"period": parts[1], "reason": parts[2]})
    return missing


def _annuals_completeness(series: Dict[str, Any]) -> Dict[str, Any]:
    """年报完整性统一判定（报告状态与同日复用同一依据，#109/#108）。

    返回 ``{"completeness", "covered", "core_ok"}``：

    - 年度覆盖：取得四份且没有应取得的缺失期，或由数据源确认整组完整。
      iFinD 短序列只有在核实首次上市日并排除上市前不适用期后才算完整；
    - 关键证据（``core_ok``）：每条年度记录五项核心金额齐备（营收/归母
      净利/经营现金流净额/总资产/总负债）；Choice 整组 ``ok`` 本身要求
      全指标齐备；
    - 可比依据：最新两期相邻且同口径。只有一年适用年报时无同比基期；
    - 非核心缺项（ROE/毛利率）、证实不适用与估值缺口不参与本判定。
    """
    years: List[Dict[str, Any]] = series.get("years") or []
    if not years:
        covered = bool(series.get("no_expected_years"))
        return {"completeness": "complete" if covered else "partial", "covered": covered, "core_ok": covered}
    missing = _annual_missing_from_series(series)
    covered = series.get("status") == "ok" or (not missing and len(years) == _EXPECTED_ANNUAL_COUNT)
    core_ok = all(year.get(field) is not None for year in years for field in _CORE_ANNUAL_FIELDS)
    adjacent = (
        len(years) >= 2
        and int(years[0].get("year") or 0) - int(years[1].get("year") or 0) == 1
    )
    comparable = len(years) >= 2 and all(
        years[0].get(key) == years[1].get(key)
        for key in ("currency", "statement_scope", "adjustment")
    )
    only_listed_year = len(years) == 1 and bool(series.get("listed_at")) and series.get("status") == "ok"
    complete = covered and core_ok and (adjacent and comparable or only_listed_year)
    return {
        "completeness": "complete" if complete else "partial",
        "covered": covered,
        "core_ok": core_ok,
    }


def _raw_code_valid(raw_code: Any) -> bool:
    """icontract 安全的 precondition：先判 isinstance 再 len()，避免 int 上 len 抛错。"""
    return isinstance(raw_code, str) and len(raw_code) > 0


@require(
    lambda raw_code: _raw_code_valid(raw_code),
    "raw_code must be a non-empty string",
)
@ensure(
    lambda result: (
        isinstance(result, dict)
        and {"stock_code", "stock_name", "status", "markdown", "analysis"}.issubset(result.keys())
    ),
    "generate_report must return the documented dict contract",
)
@ensure(
    lambda result: result["status"] in ("success", "partial", "failed", "already_exists"),
    "status must be one of success/partial/failed/already_exists",
)
def generate_report(raw_code: str, raw_name: Optional[str] = None, force_refresh: bool = False) -> Dict[str, Any]:
    """生成个股财务分析专项报告。"""
    from src.services.stock_code_utils import normalize_code

    raw = str(raw_code or "").strip()
    code = normalize_code(raw) if raw else ""
    if not code or not code.isdigit() or len(code) != 6:
        raise ValueError(f"仅支持 A 股 6 位代码：{raw_code}")
    # 显式交易所身份在路由/缓存之前按既有资格段校验（issue #109 验收反例）：
    # 000001.SH 是上证指数，剥后缀后会被误查为平安银行 000001.SZ 甚至复用其
    # 同日报告；显式后缀/前缀输入若与既有沪深普通股资格段矛盾（指数/ETF/
    # 交叉后缀），直接拒绝该请求，不剥壳降级。裸码输入不受影响。
    # 保留 normalize_code 已验证的 BJ 身份及后缀前空格。
    identity = raw.upper()
    base, dot, suffix = identity.rpartition(".")
    if dot:
        identity = f"{base.rstrip()}.{suffix}"
    elif identity.startswith("SS"):
        identity = f"SH{identity[2:]}"
    if identity not in {code, f"{code}.BJ", f"BJ{code}"}:
        from data_provider.ifind_daily_adapter import qualified_daily_identity
        if qualified_daily_identity(identity) is None:
            raise ValueError(f"证券身份与显式交易所不符或不支持：{raw_code}")
    name = (raw_name or "").strip()
    if name and code in name:
        name = name.replace(code, "").replace(".SZ", "").replace(".SH", "").strip()

    from src.core.market_policy import require_stock_market
    require_stock_market(code)
    from data_provider.mx_data_adapter import financial_refresh
    refresh_token = None
    # Fix 11: 并发锁
    if not _try_acquire_dedup_lock(code):
        if force_refresh:
            raise FinancialReportInProgressError("该股票的财务报告正在生成，请完成后再刷新")
        existing = _same_day_dedup_report(code)
        if existing is not None:
            try:
                md = Path(existing["md_path"]).read_text(encoding="utf-8")
            except OSError:
                md = ""
            return {
                "report_id": existing["id"],
                "stock_code": code,
                "stock_name": existing.get("stock_name") or code,
                "status": "already_exists",
                "markdown": md,
                "analysis": json.loads(existing.get("analysis_json") or "{}"),
            }
        raise FinancialReportInProgressError("该股票的财务报告正在生成，请完成后再重试")

    try:
        # 当天已生成过则直接返回已有报告
        existing = None if force_refresh else _same_day_dedup_report(code)
        if existing is not None:
            try:
                md = Path(existing["md_path"]).read_text(encoding="utf-8")
            except OSError:
                md = ""
            return {
                "report_id": existing["id"],
                "stock_code": code,
                "stock_name": existing.get("stock_name") or code,
                "status": "already_exists",
                "markdown": md,
                "analysis": json.loads(existing.get("analysis_json") or "{}"),
            }

        from src.config import get_config
        if not name:
            name = code
            try:
                from src.agent.tools.data_tools import _get_fetcher_manager
                if get_config().data_source_profile != "choice":
                    quote = _get_fetcher_manager().get_realtime_quote(code)
                    name = str(getattr(quote, "name", "") or "").strip() or code
            except Exception:  # noqa: BLE001
                pass

        from src.deep_research_dims.context import build_shared_context, SharedContext, _safe_fundamental
        from src.config import get_config
        # A new report (including a retry after partial acquisition) needs current inputs.
        refresh_token = financial_refresh.set((code, uuid4().hex))
        if get_config().data_source_profile == "choice":
            ctx = SharedContext(code, name, datetime.now().isoformat())
            # issue #73：财务专项报告无深研 run——聚合层按真实深研身份判定后保持
            # 既有完整聚合（Choice 补充/目标价/公司）与原 false-scope 副作用不变。
            ctx.fundamental = _safe_fundamental(code, ctx)
            if name == code:
                name = str(ctx.fundamental.get("stock_name") or code)
        else:
            ctx = build_shared_context(code, name)
        # issue #109：年报序列专项路由（iFinD 标准 API 优先、Choice 整组回退），
        # 与估值快照互不重复取数（估值仍走共享快照 _safe_fundamental）。
        series = _fetch_annual_series(code)
        # 把 code 注入 series years，方便 AkShare fallback 查毛利率
        for y in series.get("years") or []:
            y["code"] = code
        # issue #110：最新已披露季报（标准 API 锁定优先、MCP 合格补缺/承载）。
        quarterly = _fetch_quarterly_current(code, listed_at=series.get("listed_at"))

        analysis = _score_dims(series, ctx.fundamental, quarterly)

        as_of = datetime.now().isoformat(timespec="seconds")
        rid = _resolve_unique_id(_ID_PATTERN.format(ts=datetime.now()))
        md = _render(name, code, as_of, rid, analysis)
        md_path = get_report_dir() / f"{rid}.md"
        md_path.write_text(md, encoding="utf-8")
        ok = False
        try:
            from src.storage import get_db
            ok = get_db().save_financial_analysis_report(
                {
                    "id": rid, "stock_code": code, "stock_name": name,
                    "md_path": str(md_path), "health_score": analysis["health_score"],
                    "analysis_json": json.dumps(analysis, ensure_ascii=False, default=str),
                }
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("[FinAnalysis] 落库失败: %s", exc)
        return {
            "report_id": rid if ok else None,
            "stock_code": code, "stock_name": name,
            # issue #109：报告状态与同日复用同一完整性判定（completeness）；
            # 证实不适用、上市历史不足与非核心缺口不把报告降级为 partial。
            "status": ("partial" if analysis["completeness"] == "partial" else "success") if ok else "failed",
            "markdown": md, "analysis": analysis,
        }
    finally:
        if refresh_token is not None:
            financial_refresh.reset(refresh_token)
        _release_dedup_lock(code)


def _render(name: str, code: str, as_of: str, rid: str, a: Dict[str, Any]) -> str:
    from jinja2 import Environment, FileSystemLoader
    env = Environment(
        loader=FileSystemLoader(Path(__file__).parent.parent.parent / "templates"),
        autoescape=False, trim_blocks=True, lstrip_blocks=True,
    )
    md = env.get_template("financial_analysis_report.j2").render(
        stock_name=name, stock_code=code, as_of=as_of, report_id=rid, a=a,
    )
    import re as _re
    md = _re.sub(r"(?<=[\u4e00-\u9fff])(?=[A-Za-z0-9])", " ", md)
    md = _re.sub(r"(?<=[A-Za-z0-9%])(?=[\u4e00-\u9fff])", " ", md)
    return md
