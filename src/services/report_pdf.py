# -*- coding: utf-8 -*-
"""普通报告 PDF 惰性生成共享流程（政策排雷 / 供应链共用，issue #143）。

模块导入只用标准库，因此可以先做缓存命中判断，再惰性导入真实渲染器
``src.md2pdf.markdown_to_pdf_file``（可选依赖：导入失败时已缓存的 PDF
仍可下载）。报告行查找与报告 ID 由各 service 决定，下载文件名
（``Content-Disposition``）由各下载路由自行设置；本模块只负责：
缓存命中 → 读 Markdown 原文 → 渲染 → 回写生成路径。
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Callable, Optional

logger = logging.getLogger(__name__)


def get_or_render_pdf(
    md_path: str,
    cached_pdf_path: Optional[str],
    set_pdf_path: Callable[[str], bool],
) -> Optional[str]:
    """返回报告 PDF 路径：缓存命中直接返回，否则惰性生成。

    - ``cached_pdf_path`` 指向的文件存在 → 直接返回，不触发渲染；
    - 渲染器不可导入 → 告警并返回 ``None``（命中缓存的请求已在上一步返回）；
    - Markdown 文件缺失或渲染失败 → 返回 ``None``，不回写元数据；
    - ``set_pdf_path`` 返回值被忽略（保持既有基线：回写失败不影响文件下载）。
    """
    if cached_pdf_path and Path(cached_pdf_path).exists():
        return cached_pdf_path

    try:
        from src.md2pdf import markdown_to_pdf_file
    except ImportError:
        logger.warning("md2pdf 不可用，报告 PDF 暂不可用")
        return None

    md = Path(md_path)
    if not md.exists():
        return None

    result_path = markdown_to_pdf_file(
        md.read_text(encoding="utf-8"), str(md.with_suffix(".pdf"))
    )
    if not result_path:
        return None
    set_pdf_path(result_path)
    return result_path
