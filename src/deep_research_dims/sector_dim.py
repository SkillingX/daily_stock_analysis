# -*- coding: utf-8 -*-
"""F2 板块分析维度：政策倾向 / 行业基率 / 板块地位 / 景气（规则装配，不编分）。"""

from __future__ import annotations

import re
from typing import Optional

from src.deep_research_dims.context import SharedContext
from src.deep_research_dims.industry_base_rate import lookup_base_rate
from src.deep_research_dims.scenarios_dim import SOURCE_READ_ERROR_CAUSES
from src.schemas.deep_research_dims import RetainedFact, SectorDim


def _score_policy_lean(lean: Optional[str]) -> Optional[float]:
    return {"supportive": 66.0, "neutral": 50.0, "restrictive": 34.0}.get(lean or "")


# 行业批次诊断（research.errors）→ 缺口披露文案。iFinD 行业错误码来自
# _parse_industry（ifind:industry:<逗号连接错误码>）；Choice 行业查询失败复用
# scenarios_dim 的既有 SOURCE_READ_ERROR_CAUSES 映射（同一 reason_code 白名单）；
# ifind:current_info 批次失败/预算未发出用 iFinD 语境文案表。已知码映射为人话；
# 未知受控码原样保留（SourceReadError 白名单归一后的内部码，非供应商原始文本），
# 非受控格式统一按未分类处理，不透传未经校验的字符串。
_INDUSTRY_IFIND_ERROR_NOTES = {
    "no_sw_industry": "iFinD 批次未返回申万行业列",
    "field_error": "iFinD 行业字段异常",
    "security_mismatch": "iFinD 行业返回与证券不匹配",
    "industry_metadata_conflict": "iFinD 行业名称与代码生效日期互相矛盾",
    "duplicate_industry_conflict": "iFinD 同批返回互相矛盾的正式行业",
    "industry_time_in_future": "iFinD 行业截止日期晚于请求截至日（供应商未来日期）",
    "industry_metadata_missing": "iFinD 行业级别/截止日期未回显",
}
_IFIND_SOURCE_ERROR_NOTES = {
    "authentication_failed": "iFinD 登录验证暂未通过",
    "permission_denied": "当前 iFinD 权限未覆盖行业数据",
    "quota_exhausted": "iFinD 调用额度受限",
    "rate_limited": "iFinD 接口临时限流",
    "timeout": "iFinD 当前资料批次查询超时",
    "query_timeout": "iFinD 当前资料批次查询超时",
    "login_timeout": "iFinD 登录超时",
    "lock_wait_timeout": "iFinD 连接排队等待超时",
    "budget_exhausted": "本次取数预算已用尽，当前资料（估值/行业）批次未发出",
    "sdk_unavailable": "iFinD 数据连接尚未就绪",
    "invalid_configuration": "iFinD 数据源配置无效",
    "business_error": "iFinD 接口返回业务错误",
    "invalid_response": "iFinD 批次回执不完整或无法解析",
    "period_unknown": "iFinD 未回显可用交易日",
    "calendar_unavailable": "本地交易日历不可用，批次未发出",
    "source_error": "iFinD 查询未完成",
    "pre_listing": "证券未上市，无当前资料",
}
_CONTROLLED_CODE_PATTERN = re.compile(r"^[a-z0-9_]+$|^http_[1-5][0-9]{2}$")


def _safe_reason_code(code: str) -> str:
    """受控码回显：仅接受内部白名单格式（小写码/http_5xx），其余按未分类处理，
    不透传任何未经校验的字符串到披露通道。"""
    return code if _CONTROLLED_CODE_PATTERN.match(code) else "unclassified_reason"


def _industry_gap_note(research: dict, fundamental_errors: list) -> str:
    """行业批次真实失败原因 → 缺口披露（scenarios_dim 消费 research.errors 同构）。

    涵盖三类诊断：iFinD 行业错误码（research.errors）、Choice 行业查询失败
    （research.errors，复用既有映射）、iFinD 当前资料批次整体失败/预算未发出
    （ifind:current_info，research.errors 与基本面顶层 errors 都可能承载）。
    无任何诊断时返回空串（沿用既有「所属行业未取得」缺口，不造原因）。
    """
    notes: list[str] = []
    for error in list(research.get("errors") or []) + list(fundamental_errors or []):
        text = str(error)
        if text.startswith("ifind:industry:"):
            codes = [c for c in text.split(":", 2)[-1].split(",") if c]
            notes.extend(
                f"iFinD 行业批次：{_INDUSTRY_IFIND_ERROR_NOTES.get(code, _safe_reason_code(code))}"
                for code in codes
            )
        elif text.startswith("choice:industry:"):
            code = text.rsplit(":", 1)[-1]
            notes.append(
                "Choice 行业查询："
                + SOURCE_READ_ERROR_CAUSES.get(code, f"Choice查询未完成（{_safe_reason_code(code)}）")
            )
        elif text.startswith("ifind:current_info:"):
            code = text.rsplit(":", 1)[-1]
            notes.append(
                "iFinD 当前资料批次："
                + _IFIND_SOURCE_ERROR_NOTES.get(code, f"查询未完成（{_safe_reason_code(code)}）")
            )
    return "；".join(dict.fromkeys(notes))


def build_sector_dim(
    ctx: SharedContext, position_text: Optional[str] = None
) -> SectorDim:
    """F2：行业提示 → 政策倾向（industry_dna）+ 基率（规则装配）。

    position_text：产业链定位文本（含行业关键词，如"白酒酿造商"），用于行业提示
    缺失时提高基率/政策倾向命中率。

    issue #64：行业资金榜退役——rankings 字段仅为历史报告解析保留，新报告不再
    消费、不再产生"板块资金排行未取得"缺口提示。
    """
    hint = str(ctx.fundamental.get("industry_hint") or "")
    gaps: list[str] = []
    research = ctx.fundamental.get("research") or {}
    fundamental_errors = ctx.fundamental.get("errors") or []
    degraded_reason: Optional[str] = None
    if not hint:
        gap_note = _industry_gap_note(
            research if isinstance(research, dict) else {},
            fundamental_errors if isinstance(fundamental_errors, list) else [],
        )
        gap_text = "所属行业未取得" + (f"（{gap_note}）" if gap_note else "")
        gaps.append(gap_text)
        degraded_reason = gap_text + "，不能用公司名代替板块"

    policy_lean = None
    try:
        from src.services.supply_chain.industry_dna_loader import (
            lookup_industry_policy_lean,
        )

        policy_lean = lookup_industry_policy_lean(hint)
    except Exception as exc:  # noqa: BLE001
        gaps.append(f"政策倾向查询失败: {exc}")

    lookup_text = f"{hint} {position_text or ''} {ctx.stock_name}"
    base_rate, basis = lookup_base_rate(lookup_text)
    if basis == "neutral_default" and position_text:
        # 名称匹配失败时用定位文本单独再试一次（如"贵州茅台"→"白酒酿造商"）
        base_rate, basis = lookup_base_rate(str(position_text))

    score_parts = [_score_policy_lean(policy_lean)]
    if base_rate is not None:
        score_parts.append(round(30.0 + base_rate * 60.0, 2))  # 基率 0-1 → 30-90
    available = [s for s in score_parts if s is not None]
    sector_score = round(sum(available) / len(available), 2) if available else None

    # issue #71：正式 iFinD 行业的来源/级别/截止日期溯源进入维度事实与叙述；
    # 分类版本未回显按未知如实标注，不把请求文本中的版本写成返回事实。
    # 600519 二轮收敛：正式事实资格保持严格（名称+元数据齐备且无错误）——
    # 级别/截止日期未回显的名称不进正式事实、不作行业提示、不影响评分与
    # 状态，仅作低优先级未核验提示（下方 unverified 提示）。
    industry_record = (research or {}).get("industry_ifind") or {}
    retained_facts: list[RetainedFact] = []
    provenance_note = ""
    if (isinstance(industry_record, dict) and industry_record.get("name")
            and hint == str(industry_record["name"]).strip()
            and not industry_record.get("errors")):
        version = industry_record.get("classification_version")
        provenance_parts = [f"分类目录 {version}，查询观察日" if version else "分类版本未回显"]
        if industry_record.get("index_code"):
            provenance_parts.append(f"行业指数 {industry_record['index_code']}")
        retained_facts.append(RetainedFact(
            tool="industry_ifind",
            label="正式申万行业",
            value=f"{industry_record['name']}（级别 {industry_record.get('level') or '未知'}，代码 {industry_record.get('code') or '未回显'}）",
            source="ifind",
            period=str(industry_record.get("as_of") or ""),
            qualification=f"单源事实；{'，'.join(provenance_parts)}；未独立核验",
        ))
        if not industry_record.get("code"):
            provenance_parts.append("行业代码未回显")
        provenance_note = (
            f"行业来源：iFinD 申万{industry_record.get('level') or '未知'}"
            f"（截至 {industry_record.get('as_of') or '未知'}，"
            + "，".join(provenance_parts) + "）；"
        )

    # 低优先级未核验提示（600519 真实验收：该批次确实命中级别/截止日期未回显）：
    # 证券匹配合法的供应商行业名称在元数据未回显时不构成正式行业记录——不提升
    # 评分、不改变受限状态，仅在叙述尾部披露供人工核对；下次真实批次回显齐全
    # 时该键不会出现，提示自然消失。
    unverified = (research or {}).get("industry_name_unverified") or {}
    unverified_note = ""
    if isinstance(unverified, dict) and unverified.get("name"):
        unverified_note = (
            f"另有供应商行业名称「{unverified['name']}」因级别/截止日期未回显，"
            "未作为正式行业采用，仅供参考（未核验）。"
        )

    return SectorDim(
        status="ok" if hint else "degraded",
        degraded_reason=degraded_reason,
        sector_hint=hint,
        policy_lean=policy_lean,
        base_rate=base_rate,
        base_rate_basis=basis,
        rankings={},
        data_gaps=gaps,
        sector_score=sector_score,
        retained_facts=retained_facts,
        narrative=(
            f"板块「{hint or '未识别'}」：政策倾向 {policy_lean or '未知'}，行业基率 {base_rate}（{basis}）；"
            f"板块得分 {sector_score or '缺数据'}。"
            + (f" {provenance_note}" if provenance_note else "")
            + (f" {unverified_note}" if unverified_note else "")
        ),
    )
