# -*- coding: utf-8 -*-
"""基本面分析模块端点（5 个，挂 /api/v1/fundamentals，继承全局 AuthMiddleware）。"""

from __future__ import annotations

import asyncio
import logging
import re
from pathlib import Path
from typing import Annotated, Any, Literal, Optional

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, ConfigDict, Field

from src.services import fundamentals_service
from src.storage import get_db

logger = logging.getLogger(__name__)

router = APIRouter()

_REPORT_ID_RE = re.compile(r"^fd_\d{12}(_\d+)?$")


def _validate_id(report_id: str) -> str:
    if not report_id or not _REPORT_ID_RE.fullmatch(report_id):
        raise HTTPException(status_code=404, detail="报告不存在")
    return report_id


class FundamentalsGenerateResponse(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, validate_assignment=True)

    report_id: Annotated[str, Field(pattern=r"^fd_\d{12}(_\d+)?$")] | None
    stock_code: Annotated[str, Field(pattern=r"^\d{6}$")]
    stock_name: str
    status: Literal["success", "partial", "failed", "already_exists"]
    markdown: str
    dims: dict[str, Any]


@router.post("/generate", response_model=FundamentalsGenerateResponse)
async def generate(stock_code: str, stock_name: Optional[str] = None, force_refresh: Literal["true", "false"] = "false") -> dict[str, Any]:
    """同步生成基本面专项报告；在配置时限内研究，未完成章节显式降级。"""
    from src.core.market_policy import require_stock_market
    require_stock_market(stock_code)

    try:
        return await asyncio.to_thread(
            fundamentals_service.generate_fundamentals_report, stock_code, stock_name, force_refresh == "true"
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:  # noqa: BLE001
        logger.error("[Fundamentals] 生成失败: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail=f"生成失败：{exc}")


@router.get("/reports")
async def list_reports(
    stock_code: Optional[str] = None,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
):
    rows, total = await asyncio.to_thread(
        get_db().list_fundamentals_reports, stock_code, limit, offset
    )
    return {"success": True, "data": rows, "total": total}


def _read_body_or_404(record: dict[str, Any]) -> str:
    """端点共用读取（issue #124）：缺失/空白 → 404（版本已删除同语义）；
    权限/解码等实际读取故障 → 503（与「版本已删除」不同提示，如实上报）。"""
    try:
        return fundamentals_service.read_report_body(record)
    except fundamentals_service.ReportBodyMissing:
        raise HTTPException(status_code=404, detail="报告文件不存在")  # noqa: B904
    except (OSError, UnicodeDecodeError) as exc:
        logger.error("[Fundamentals] 报告正文读取失败 %s: %s", record.get("id"), exc)
        raise HTTPException(status_code=503, detail="报告正文读取失败，请稍后重试或联系管理员")  # noqa: B904


@router.get("/reports/{report_id}")
async def get_report(report_id: str):
    _validate_id(report_id)
    record = await asyncio.to_thread(get_db().get_fundamentals_report, report_id)
    if record is None:
        raise HTTPException(status_code=404, detail="报告不存在")
    # 详情与下载同一真实文件口径（issue #124）：不以质量声明或 dims 重渲染
    # 掩盖正文状态；真实正文只读一次。
    body = await asyncio.to_thread(_read_body_or_404, record)
    record["markdown"] = fundamentals_service.report_markdown(record, body)
    return {"success": True, "data": record}


@router.get("/reports/{report_id}/markdown")
async def download_markdown(report_id: str, download: int = 0):
    _validate_id(report_id)
    record = await asyncio.to_thread(get_db().get_fundamentals_report, report_id)
    if record is None:
        raise HTTPException(status_code=404, detail="报告不存在")
    body = await asyncio.to_thread(_read_body_or_404, record)
    return PlainTextResponse(
        fundamentals_service.report_markdown(record, body), media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{report_id}.md"'} if download else None,
    )


@router.delete("/reports/{report_id}")
async def delete_report(report_id: str):
    _validate_id(report_id)
    paths = await asyncio.to_thread(get_db().delete_fundamentals_report, report_id)
    if paths is None:
        raise HTTPException(status_code=404, detail="报告不存在")
    for key in ("md_path", "pdf_path"):
        p = paths.get(key)
        if p:
            try:
                Path(p).unlink(missing_ok=True)
            except OSError:
                pass
    return {"success": True, "deleted": report_id}
