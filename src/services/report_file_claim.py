# -*- coding: utf-8 -*-
"""报告文件预占共享原语（issue #159）：专项存档的原子独占分配。

两处专项存档入口（``financial_analysis_service._claim_report_file`` /
``sector_analysis_service._claim_report_file``，issue #125 建立的对齐边界）
原各自内联同一段循环；本模块合并为单一实现，减少修复存档冲突时要改的
入口。caller 继续持有各自的 ID 形状/候选规则（``make_candidate``）、占用
查询绑定（``db_occupied``）与耗尽日志；行为契约只在一处承载，见
:func:`claim_report_file`。
"""

from __future__ import annotations

import os
from uuid import uuid4
from pathlib import Path
from typing import Callable, Optional, Tuple


def claim_report_file(
    dir_: Path,
    make_candidate: Callable[[], str],
    db_occupied: Callable[[str], bool],
) -> Optional[Tuple[str, Path]]:
    """原子独占创建报告预占文件，返回 (报告 id, 路径)；重试耗尽返回 ``None``。

    ``make_candidate`` 每轮生成一个候选 ID（极小概率随机冲突由循环重试兜底，
    不是无碰撞保证）；``db_occupied`` 返回该候选 ID 是否已有数据库记录；抛出
    异常表示查库故障（与「无记录」不同）：清理本请求预占文件后原样上抛，由
    调用方沿各自失败契约收敛。
    历史版本免于覆盖或删除：仅剩记录的旧 ID 被跳过，不在其上重建。
    """
    for _ in range(0, 100):
        candidate = make_candidate()
        path = dir_ / f"{candidate}.md"
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        except FileExistsError:
            continue
        os.close(fd)
        try:
            occupied = db_occupied(candidate)
        except Exception:  # noqa: BLE001 - 查库故障：不留预占空文件
            path.unlink(missing_ok=True)
            raise
        if occupied:
            path.unlink(missing_ok=True)
            continue
        return candidate, path
    return None


def claim_stock_report(
    directory: Path, base_id: str, lookup: Callable[[str], object | None],
) -> Tuple[str, Path]:
    """随机数字后缀避免删除后同分钟复用旧编号，独占与查库负责碰撞保护。"""
    claim = claim_report_file(
        directory, lambda: f"{base_id}_{uuid4().int}", lambda rid: lookup(rid) is not None,
    )
    if claim is None:
        raise RuntimeError("无法分配报告编号")
    return claim
