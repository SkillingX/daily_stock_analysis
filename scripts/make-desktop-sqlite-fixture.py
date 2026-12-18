# -*- coding: utf-8 -*-
"""生成桌面端验收用的真实 SQLite 业务库 fixture（Issue #179）。

用法::

    python scripts/make-desktop-sqlite-fixture.py --dir <输出目录> --stem <前缀>

产出（同一目录）：
- ``stock_analysis.db``：含 ``<stem>-main``（已 checkpoint 进主库）
- ``stock_analysis.db-wal``：含 ``<stem>-wal``（已提交、未 checkpoint）
- ``frozen/``：连接关闭前冻结的主库与 WAL 副本（真实桌面验收直接
  使用该目录，避免 SQLite 关闭时把 WAL 合并回主库）

schema 经 ``AnalysisHistory.__table__`` 与生产完全一致（真实
``GET /api/v1/history`` 读取所用的全部基线列都在场），供 Windows/macOS
安装验收与 Node 端到端测试构造可区分的记录身份。
"""

from __future__ import annotations

import argparse
import shutil
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.storage import AnalysisHistory, DatabaseManager  # noqa: E402


def build_fixture(directory: Path, stem: str) -> int:
    directory = directory.resolve()
    directory.mkdir(parents=True, exist_ok=True)
    database = directory / "stock_analysis.db"

    # 经 ORM 元数据建立与生产一致的完整 schema（含基线列）。
    DatabaseManager.reset_instance()
    DatabaseManager(db_url=f"sqlite:///{database}")
    DatabaseManager.reset_instance()

    connection = sqlite3.connect(database)
    try:
        if connection.execute("PRAGMA journal_mode=WAL").fetchone() != ("wal",):
            print("ERROR: fixture database is not in WAL mode", file=sys.stderr)
            return 1
        expected_columns = {column.name for column in AnalysisHistory.__table__.columns}
        present_columns = {row[1] for row in connection.execute("PRAGMA table_info(analysis_history)")}
        missing = expected_columns - present_columns
        if missing:
            print(
                "ERROR: fixture schema missing production columns: "
                + ",".join(sorted(missing)),
                file=sys.stderr,
            )
            return 1
        connection.execute("PRAGMA wal_autocheckpoint=0")
        connection.commit()
        if connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0] != 0:
            print("ERROR: initial checkpoint failed", file=sys.stderr)
            return 1
        connection.execute(
            "INSERT INTO analysis_history (query_id, code, name, report_type, analysis_summary, raw_result, created_at) "
            "VALUES (?, '600519', '贵州茅台', 'simple', ?, ?, datetime('now'))",
            (f"{stem}-main", f"{stem} 主库记录", '{"summary": "' + stem + ' main"}'),
        )
        connection.commit()
        if connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0] != 0:
            print("ERROR: main-record checkpoint failed", file=sys.stderr)
            return 1
        connection.execute(
            "INSERT INTO analysis_history (query_id, code, name, report_type, analysis_summary, raw_result, created_at) "
            "VALUES (?, '600519', '贵州茅台', 'simple', ?, ?, datetime('now'))",
            (f"{stem}-wal", f"{stem} WAL 记录", '{"summary": "' + stem + ' wal"}'),
        )
        connection.commit()
        wal = database.with_name(database.name + "-wal")
        if wal.stat().st_size <= 32:
            print("ERROR: WAL sidecar was not populated", file=sys.stderr)
            return 1
        # 连接关闭时 SQLite 会把 WAL checkpoint 合并回主库并删除
        # sidecar，所以必须在连接仍打开时复制冻结副本。
        frozen = directory / "frozen"
        frozen.mkdir(exist_ok=True)
        shutil.copy2(database, frozen / database.name)
        shutil.copy2(wal, frozen / wal.name)
    finally:
        connection.close()
    print(f"fixture written: {directory} (ids {stem}-main / {stem}-wal)")
    print(f"frozen copies for acceptance: {frozen}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dir", type=Path, required=True, help="fixture 输出目录")
    parser.add_argument("--stem", type=str, required=True, help="记录身份前缀")
    args = parser.parse_args(argv)
    return build_fixture(args.dir.resolve(), args.stem)


if __name__ == "__main__":
    sys.exit(main())
