"""桌面端升级/恢复前的数据库业务身份校验（Issue #179）。

Electron 桌面端在启动可写后端前，通过 bundled backend 的
``--desktop-db-identity-check`` 入口确认待打开的 SQLite 库确实是
本应用的业务库：读取具体业务表的记录身份（全表有序流式摘要），
而不是只依赖 ``PRAGMA integrity_check`` 等文件级完整性结果，
避免在空库或半恢复库上启动写入。
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import sys
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Iterator, Optional

SQLITE_HEADER_MAGIC = b"SQLite format 3\x00"
OK_REASON = "ok"
# 生产读取历史报告所必需的基线列（最老 schema 已具备；后续迁移列
# 不在此列，旧库在迁移后合法）。仅有 (id, query_id) 的合成 schema
# 不被视为有效业务库。
REQUIRED_HISTORY_COLUMNS = frozenset(
    {"id", "query_id", "code", "name", "report_type", "analysis_summary", "created_at"}
)

_IDENTITY_ROW_SEPARATOR = "\x1f"
_IDENTITY_RECORD_SEPARATOR = "\x1e"


@dataclass(frozen=True)
class DesktopDbIdentityReport:
    """单个 SQLite 库的业务身份校验结果。

    ``identity_digest`` 是按 ``id`` 升序对全部 ``(id, query_id)``
    做流式 SHA-256 的结果：与 ``analysis_history_count`` 一起使用，
    能检出「数量相同但记录被替换」的情形，且不在报告或日志里
    暴露整批业务数据。count 与 digest 来自同一次有序读扫描，
    保证同一读快照。
    """

    database_path: str
    valid: bool
    reason: str
    analysis_history_count: int
    identity_digest: str

    def to_json_text(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False)


def invalid_report(database_path: Path, reason: str) -> DesktopDbIdentityReport:
    return DesktopDbIdentityReport(
        database_path=str(database_path),
        valid=False,
        reason=reason,
        analysis_history_count=-1,
        identity_digest="",
    )


def _open_read_only(db_path: Path) -> sqlite3.Connection:
    """以 URI ``mode=ro`` 打开库，绝不创建或改写被校验文件。

    ``Path.as_uri()`` 由标准库处理 Windows 盘符、空格与 URI 转义。
    现代 SQLite 在目录与 sidecar 允许时能以只读方式恢复读取有效
    WAL；目录不可写导致的打开失败按无效处理，由调用方走恢复提示。
    """
    uri = f"{db_path.resolve().as_uri()}?mode=ro"
    return sqlite3.connect(uri, uri=True)


def cleanup_tmp_sidecars(sidecars: list[Path]) -> None:
    """清理 helper 自己产生的临时 SQLite sidecar 残留。"""
    for residue in sidecars:
        try:
            residue.unlink()
        except FileNotFoundError:
            pass


def _iter_identity_rows(connection: sqlite3.Connection) -> Iterator[Any]:
    yield from connection.execute(
        "SELECT id, query_id FROM analysis_history ORDER BY id ASC"
    )


def check_database_identity(db_path: Path) -> DesktopDbIdentityReport:
    """确认给定 SQLite 库可读且含业务历史表，返回身份摘要。

    调用契约：传入副本或已停止写入的库。连接为只读（``mode=ro``），
    只执行 SELECT；已提交但未 checkpoint 的 WAL 记录计入身份结果，
    主库与 WAL 文件字节保持不变。
    """
    db_path = Path(db_path)
    if not db_path.exists():
        return invalid_report(db_path, "missing")

    try:
        with db_path.open("rb") as handle:
            header = handle.read(len(SQLITE_HEADER_MAGIC))
    except OSError as exc:
        return invalid_report(db_path, f"unreadable-file: {exc}")
    if header != SQLITE_HEADER_MAGIC:
        return invalid_report(db_path, "not-sqlite")

    connection: Optional[sqlite3.Connection] = None
    try:
        connection = _open_read_only(db_path)
        present_columns = {
            str(row[1])
            for row in connection.execute("PRAGMA table_info(analysis_history)")
        }
        missing_columns = REQUIRED_HISTORY_COLUMNS - present_columns
        if missing_columns:
            return invalid_report(
                db_path,
                "incomplete-analysis-history-schema: missing "
                + ",".join(sorted(missing_columns)),
            )
        digest = hashlib.sha256()
        count = 0
        for row_id, query_id in _iter_identity_rows(connection):
            count += 1
            query_text = "" if query_id is None else str(query_id)
            digest.update(
                f"{row_id}{_IDENTITY_ROW_SEPARATOR}{query_text}{_IDENTITY_RECORD_SEPARATOR}".encode(
                    "utf-8"
                )
            )
    except sqlite3.OperationalError as exc:
        message = str(exc)
        if "no such table" in message:
            return invalid_report(db_path, f"missing-analysis-history-table: {message}")
        return invalid_report(db_path, f"unreadable: {message}")
    except sqlite3.DatabaseError as exc:
        return invalid_report(db_path, f"not-sqlite: {exc}")
    finally:
        if connection is not None:
            connection.close()

    return DesktopDbIdentityReport(
        database_path=str(db_path),
        valid=True,
        reason=OK_REASON,
        analysis_history_count=count,
        identity_digest=digest.hexdigest(),
    )


def create_logical_snapshot(source_db: Path, output_db: Path) -> DesktopDbIdentityReport:
    """把源库（含已提交 WAL）合并备份为单文件逻辑快照并校验身份。

    调用契约：源库已停止写入（桌面端都在后端退出后调用）。
    使用 sqlite3 ``Connection.backup`` 产出完整逻辑快照——不是逐文件
    物理复制，输出没有 sidecar，不存在半恢复组。输出先写临时名再
    ``os.replace`` 原子落位；任何失败都不产出输出文件，也不改动源。
    输出已存在或旁边有其他 sidecar 时拒绝执行，防止覆盖既有独立
    快照或让逻辑快照落在无关 WAL 旁；输出库在备份后转为 DELETE
    journal 模式，读回校验不留临时 sidecar 残留。
    """
    source_db = Path(source_db)
    output_db = Path(output_db)
    if source_db.resolve() == output_db.resolve():
        return invalid_report(source_db, "same-path: source and output must differ")
    if not source_db.exists():
        return invalid_report(source_db, "missing")
    try:
        with source_db.open("rb") as handle:
            header = handle.read(len(SQLITE_HEADER_MAGIC))
    except OSError as exc:
        return invalid_report(source_db, f"unreadable-file: {exc}")
    if header != SQLITE_HEADER_MAGIC:
        return invalid_report(source_db, "not-sqlite")

    if output_db.exists():
        return invalid_report(source_db, "output-exists: refusing to overwrite an existing snapshot")
    for suffix in ("-wal", "-shm"):
        if Path(f"{output_db}{suffix}").exists():
            return invalid_report(
                source_db, f"output-sidecar: refusing to publish beside an unrelated {suffix} file"
            )

    output_db.parent.mkdir(parents=True, exist_ok=True)
    # 同目录唯一临时名：并发调用互不覆盖；发布用硬链接占位保证排他。
    tmp_output = output_db.parent / f"{output_db.name}.snapshot-tmp-{os.getpid()}-{uuid.uuid4().hex[:12]}"
    tmp_sidecars = [Path(f"{tmp_output}{suffix}") for suffix in ("-wal", "-shm")]

    def cleanup_tmp() -> None:
        for residue in (tmp_output, *tmp_sidecars):
            try:
                residue.unlink()
            except FileNotFoundError:
                pass

    cleanup_tmp()

    source: Optional[sqlite3.Connection] = None
    destination: Optional[sqlite3.Connection] = None
    try:
        # 源连接用只读 URI 打开：避免普通连接关闭时把源 WAL
        # checkpoint 合并回源库、改动被备份的原始文件。
        source = _open_read_only(source_db)
        destination = sqlite3.connect(str(tmp_output))
        source.backup(destination)
        # 输出转 DELETE journal 模式：单文件产物，读回不再产生 sidecar。
        destination.execute("PRAGMA journal_mode=DELETE")
        destination.commit()
    except sqlite3.Error as exc:
        cleanup_tmp()
        return invalid_report(source_db, f"snapshot-failed: {exc}")
    finally:
        for connection in (destination, source):
            if connection is not None:
                connection.close()
    cleanup_tmp_sidecars(tmp_sidecars)

    snapshot_report = check_database_identity(tmp_output)
    if not snapshot_report.valid:
        cleanup_tmp()
        return invalid_report(source_db, f"snapshot-identity-invalid: {snapshot_report.reason}")

    source_report = check_database_identity(source_db)
    if (
        not source_report.valid
        or source_report.analysis_history_count != snapshot_report.analysis_history_count
        or source_report.identity_digest != snapshot_report.identity_digest
    ):
        cleanup_tmp()
        return invalid_report(
            source_db,
            "snapshot-identity-mismatch: "
            f"source={source_report.reason}/{source_report.analysis_history_count}/{source_report.identity_digest[:16]} "
            f"snapshot={snapshot_report.analysis_history_count}/{snapshot_report.identity_digest[:16]}",
        )

    try:
        # 硬链接发布：输出已存在时失败（排他），不覆盖既有独立快照。
        os.link(tmp_output, output_db)
    except OSError as exc:
        cleanup_tmp()
        return invalid_report(source_db, f"output-exists: refusing to overwrite an existing snapshot ({exc})")
    cleanup_tmp()
    return DesktopDbIdentityReport(
        database_path=str(output_db),
        valid=True,
        reason=OK_REASON,
        analysis_history_count=snapshot_report.analysis_history_count,
        identity_digest=snapshot_report.identity_digest,
    )


def _write_cli_report(report: DesktopDbIdentityReport, report_path: Optional[str]) -> bool:
    payload = report.to_json_text()
    if report_path:
        try:
            Path(report_path).write_text(payload + "\n", encoding="utf-8")
        except OSError as exc:
            print(f"ERROR: failed to write identity report: {exc}", file=sys.stderr)
            return False
    else:
        print(payload)
    return True


def run_desktop_db_identity_check_cli(db_path: str, report_path: Optional[str]) -> int:
    """CLI 入口：校验后写出 JSON 报告，exit 0 表示有效业务库。"""
    report = check_database_identity(Path(db_path))
    if not _write_cli_report(report, report_path):
        return 1
    if not report.valid:
        print(
            f"ERROR: desktop database identity check failed: {db_path} ({report.reason})",
            file=sys.stderr,
        )
        return 1
    return 0


def run_desktop_db_snapshot_cli(
    source_path: str, output_path: str, report_path: Optional[str]
) -> int:
    """CLI 入口：产出并校验逻辑快照，exit 0 表示快照有效且与源身份一致。"""
    if not output_path:
        print(
            "ERROR: --desktop-db-snapshot-output is required with --desktop-db-snapshot",
            file=sys.stderr,
        )
        return 1
    report = create_logical_snapshot(Path(source_path), Path(output_path))
    if not _write_cli_report(report, report_path):
        return 1
    if not report.valid:
        print(
            f"ERROR: desktop database snapshot failed: {source_path} ({report.reason})",
            file=sys.stderr,
        )
        return 1
    return 0
