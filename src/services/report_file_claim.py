# -*- coding: utf-8 -*-
"""报告文件预占共享原语（issue #159）：财务与板块专项存档的原子独占分配。

两处专项存档入口（``financial_analysis_service._claim_report_file`` /
``sector_analysis_service._claim_report_file``，issue #125 建立的对齐边界）
原各自内联同一段循环；本模块合并为单一实现，减少修复存档冲突时要改的
入口。caller 继续持有各自的 ID 形状/候选规则（``make_candidate``）、占用
查询绑定（``db_occupied``）与耗尽日志——本原语只承载共享语义：

- ``O_CREAT|O_EXCL`` 原子独占创建：同秒/同分钟并发请求不共享同一文件；
- 打开成功即关描述符（独占声明已生效，正文由调用方经返回的 Path 写入）；
- ``db_occupied`` 记录占用探测：已有 DB 记录的候选直接跳过（分配不重用
  有记录但缺正文的 ID），查询故障时清掉本轮预占的空文件后原样上抛；
- 只清理本请求独占创建的路径，不动他人存档；
- 重试耗尽返回 ``None``（耗尽日志按各服务既有文案由 caller 记录）。
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Callable, Optional, Tuple


def claim_report_file(
    dir_: Path,
    make_candidate: Callable[[], str],
    db_occupied: Callable[[str], bool],
) -> Optional[Tuple[str, Path]]:
    """原子独占创建报告预占文件，返回 (报告 id, 路径)；重试耗尽返回 ``None``。

    ``make_candidate`` 每轮生成一个候选 ID（极小概率随机冲突由循环重试兜底，
    不是无碰撞保证）；``db_occupied`` 返回该候选 ID 是否已有数据库记录。
    历史版本免于覆盖或删除：仅剩记录的旧 ID 被跳过，不在其上重建。
    """
    for _ in range(0, 100):
        candidate = make_candidate()
        path = dir_ / f"{candidate}.md"
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        except FileExistsError:
            continue
        # open 成功即关描述符（独占声明已生效，后续经 Path 写正文）；
        # 查库占用/抛错时同样清掉刚预占的空文件（不删他人文件——该路径
        # 由本请求 O_EXCL 独占创建，删除只涉及本请求的预占）。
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
