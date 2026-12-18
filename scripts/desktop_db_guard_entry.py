# -*- coding: utf-8 -*-
"""Windows NSIS 预安装数据库备份 helper 的 PyInstaller 入口（Issue #179）。

从 ``src/services/desktop_db_guard`` 同一实现构建 onefile 控制台工具，
供 NSIS ``customCheckAppRunning`` 在旧安装文件被卸载前调用：
把旧库（含已提交 WAL）合并为单文件逻辑快照并校验业务身份。
只依赖标准库，保持 helper 体积小、无第三方依赖。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.services.desktop_db_guard import (  # noqa: E402
    run_desktop_db_identity_check_cli,
    run_desktop_db_snapshot_cli,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Desktop SQLite identity check / logical snapshot helper"
    )
    parser.add_argument(
        "--desktop-db-identity-check",
        type=str,
        default=None,
        help="只读校验库业务身份后退出（库路径）",
    )
    parser.add_argument(
        "--desktop-db-snapshot",
        type=str,
        default=None,
        help="把源库（含已提交 WAL）合并为单文件逻辑快照（源库路径）",
    )
    parser.add_argument(
        "--desktop-db-snapshot-output",
        type=str,
        default=None,
        help="逻辑快照输出库路径（先写临时名再原子落位）",
    )
    parser.add_argument(
        "--desktop-db-identity-report",
        type=str,
        default=None,
        help="校验/快照结果 JSON 输出路径",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.desktop_db_snapshot:
        return run_desktop_db_snapshot_cli(
            source_path=args.desktop_db_snapshot,
            output_path=args.desktop_db_snapshot_output or "",
            report_path=args.desktop_db_identity_report,
        )
    if args.desktop_db_identity_check:
        return run_desktop_db_identity_check_cli(
            db_path=args.desktop_db_identity_check,
            report_path=args.desktop_db_identity_report,
        )
    print(
        "ERROR: specify --desktop-db-snapshot or --desktop-db-identity-check",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    sys.exit(main())
