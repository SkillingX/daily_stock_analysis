# -*- coding: utf-8 -*-
"""政策排雷 / 供应链报告超额清理共用的事务外文件清理（issue #149）。"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Mapping, Optional, Sequence


def unlink_pruned_report_files(
    pruned: Sequence[Mapping[str, Optional[str]]],
    log: logging.Logger,
    tag: str,
) -> None:
    """删除已被数据库流程提交剪枝的记录的 md/pdf 文件（调用方先提交、后清理）。

    单个文件删除失败仅告警后继续，不抛出。
    """
    for paths in pruned:
        for key in ("md_path", "pdf_path"):
            p = paths.get(key)
            if p:
                try:
                    Path(p).unlink(missing_ok=True)
                except OSError as exc:
                    log.warning("[%s] 清理删除文件失败 %s: %s", tag, p, exc)
    if pruned:
        log.info("[%s] 清理超额报告 %d 份", tag, len(pruned))
