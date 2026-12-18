"""桌面端数据库业务身份校验守护测试（Issue #179）。

覆盖 ``src/services/desktop_db_guard`` 的库身份判定与 bundled backend
的 ``--desktop-db-identity-check`` CLI 入口：校验以业务记录为准，
不以 ``PRAGMA integrity_check`` 通过作为业务身份证据。
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import subprocess
import sys
from hashlib import sha256
from pathlib import Path

import pytest

from src.services.desktop_db_guard import check_database_identity, create_logical_snapshot
from src.services import desktop_db_guard

MAIN_PY = Path(__file__).resolve().parent.parent / "main.py"


def build_wal_fixture(root: Path, stem: str) -> Path:
    """构造真实旧库形态：主库含一条已 checkpoint 记录，WAL 另含一条。

    在连接仍打开时复制文件，避免关闭连接时 SQLite 自动 checkpoint
    把 WAL 合并回主库。
    """
    root.mkdir(parents=True, exist_ok=True)
    database = root / "stock_analysis.db"
    connection = sqlite3.connect(database)
    try:
        assert connection.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
        connection.execute("PRAGMA wal_autocheckpoint=0")
        connection.execute(
            "CREATE TABLE analysis_history ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, query_id VARCHAR(64), "
            "code VARCHAR(10) NOT NULL, name VARCHAR(50), report_type VARCHAR(16), "
            "analysis_summary TEXT, created_at DATETIME)"
        )
        connection.commit()
        assert connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0] == 0
        connection.execute(
            "INSERT INTO analysis_history (query_id, code) VALUES (?, '600519')",
            (f"{stem}-main",),
        )
        connection.commit()
        assert connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0] == 0
        connection.execute(
            "INSERT INTO analysis_history (query_id, code) VALUES (?, '600519')",
            (f"{stem}-wal",),
        )
        connection.commit()
        wal = database.with_name(database.name + "-wal")
        assert wal.stat().st_size > 32
        frozen = root / "frozen"
        frozen.mkdir(exist_ok=True)
        shutil.copy2(database, frozen / database.name)
        shutil.copy2(wal, frozen / (database.name + "-wal"))
    finally:
        connection.close()
    return frozen / database.name


def file_sha256(path: Path) -> str:
    digest = sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def test_valid_database_reports_wal_commits(tmp_path: Path) -> None:
    database = build_wal_fixture(tmp_path, "old-source")
    wal = database.with_name(database.name + "-wal")
    database_sha = file_sha256(database)
    wal_sha = file_sha256(wal)

    report = check_database_identity(database)

    assert report.valid is True
    assert report.reason == "ok"
    assert report.analysis_history_count == 2
    assert len(report.identity_digest) == 64
    # mode=ro 校验不得改动被校验的库文件：主库与 WAL 字节保持不变。
    assert file_sha256(database) == database_sha
    assert file_sha256(wal) == wal_sha


def test_identity_digest_detects_same_count_replacement(tmp_path: Path) -> None:
    first = build_wal_fixture(tmp_path / "first", "old-source")
    second = build_wal_fixture(tmp_path / "second", "old-source")

    first_report = check_database_identity(first)
    second_root = second.parent
    connection = sqlite3.connect(second)
    try:
        connection.execute(
            "DELETE FROM analysis_history WHERE query_id = ?", ("old-source-main",)
        )
        connection.execute(
            "INSERT INTO analysis_history (query_id, code) VALUES (?, '600519')",
            ("replaced-main",),
        )
        connection.commit()
    finally:
        connection.close()

    second_report = check_database_identity(second)

    assert first_report.analysis_history_count == 2
    assert second_report.analysis_history_count == 2
    assert first_report.identity_digest != second_report.identity_digest


def test_missing_database_is_invalid(tmp_path: Path) -> None:
    report = check_database_identity(tmp_path / "absent.db")

    assert report.valid is False
    assert report.reason.startswith("missing")


def test_non_sqlite_file_is_invalid(tmp_path: Path) -> None:
    database = tmp_path / "stock_analysis.db"
    database.write_bytes(b"Invalid SQLite recovery fixture")

    report = check_database_identity(database)

    assert report.valid is False
    assert report.reason.startswith("not-sqlite")


def test_database_without_history_table_is_invalid(tmp_path: Path) -> None:
    database = tmp_path / "stock_analysis.db"
    connection = sqlite3.connect(database)
    try:
        connection.execute("CREATE TABLE unrelated_table (id INTEGER PRIMARY KEY)")
        connection.commit()
    finally:
        connection.close()

    report = check_database_identity(database)

    assert report.valid is False
    assert (
        report.reason.startswith("missing-analysis-history-table")
        or report.reason.startswith("incomplete-analysis-history-schema")
    )


def test_empty_history_table_is_valid_business_database(tmp_path: Path) -> None:
    database = tmp_path / "stock_analysis.db"
    connection = sqlite3.connect(database)
    try:
        connection.execute(
            "CREATE TABLE analysis_history ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, query_id VARCHAR(64), "
            "code VARCHAR(10) NOT NULL, name VARCHAR(50), report_type VARCHAR(16), "
            "analysis_summary TEXT, created_at DATETIME)"
        )
        connection.commit()
    finally:
        connection.close()

    report = check_database_identity(database)

    assert report.valid is True
    assert report.analysis_history_count == 0
    assert report.identity_digest


def test_cli_identity_check_writes_report_for_valid_database(
    tmp_path: Path,
) -> None:
    database = build_wal_fixture(tmp_path, "legacy")
    report_path = tmp_path / "identity-report.json"

    completed = subprocess.run(
        [
            sys.executable,
            str(MAIN_PY),
            "--desktop-db-identity-check",
            str(database),
            "--desktop-db-identity-report",
            str(report_path),
        ],
        cwd=str(MAIN_PY.parent),
        env={"PATH": "/usr/bin:/bin", "ENV_FILE": str(tmp_path / "absent.env")},
        capture_output=True,
        text=True,
        timeout=180,
    )

    assert completed.returncode == 0, completed.stderr
    payload = json.loads(report_path.read_text(encoding="utf-8"))
    assert payload["valid"] is True
    assert payload["analysis_history_count"] == 2
    assert len(payload["identity_digest"]) == 64


def test_cli_identity_check_fails_for_corrupt_database(tmp_path: Path) -> None:
    database = tmp_path / "stock_analysis.db"
    database.write_bytes(b"Invalid SQLite recovery fixture")
    report_path = tmp_path / "identity-report.json"

    completed = subprocess.run(
        [
            sys.executable,
            str(MAIN_PY),
            "--desktop-db-identity-check",
            str(database),
            "--desktop-db-identity-report",
            str(report_path),
        ],
        cwd=str(MAIN_PY.parent),
        env={"PATH": "/usr/bin:/bin", "ENV_FILE": str(tmp_path / "absent.env")},
        capture_output=True,
        text=True,
        timeout=180,
    )

    assert completed.returncode == 1
    payload = json.loads(report_path.read_text(encoding="utf-8"))
    assert payload["valid"] is False


def test_logical_snapshot_merges_wal_and_matches_source_identity(tmp_path: Path) -> None:
    source = build_wal_fixture(tmp_path / "source", "old-source")
    source_wal = source.with_name(source.name + "-wal")
    source_sha = file_sha256(source)
    wal_sha = file_sha256(source_wal)
    output = tmp_path / "staging" / "snapshot.db"

    report = create_logical_snapshot(source, output)

    assert report.valid is True
    assert report.analysis_history_count == 2
    assert len(report.identity_digest) == 64
    # 输出是单文件逻辑快照：无 sidecar，可读出与源一致的记录身份。
    assert not output.with_name(output.name + "-wal").exists()
    assert not output.with_name(output.name + "-shm").exists()
    snapshot_report = check_database_identity(output)
    assert snapshot_report.valid is True
    assert snapshot_report.identity_digest == report.identity_digest
    # 只读源页：源主库与 WAL 字节保持不变。
    assert file_sha256(source) == source_sha
    assert file_sha256(source_wal) == wal_sha


def test_logical_snapshot_fails_for_corrupt_source_and_leaves_no_output(tmp_path: Path) -> None:
    source = tmp_path / "corrupt.db"
    source.write_bytes(b"Invalid SQLite recovery fixture")
    output = tmp_path / "staging" / "snapshot.db"

    report = create_logical_snapshot(source, output)

    assert report.valid is False
    assert not output.exists()


def test_logical_snapshot_identity_failure_leaves_no_temporary_output(tmp_path: Path) -> None:
    """复审实锤回归：身份校验失败不残留 snapshot-tmp 临时产物、不产出输出。

    真实 SQLite 库但无业务历史表：备份成功而身份校验失败（identity-invalid），
    外层 try/finally 必须清掉同目录唯一临时输出。
    """
    database = tmp_path / "unrelated.db"
    connection = sqlite3.connect(database)
    try:
        connection.execute("CREATE TABLE unrelated (id INTEGER PRIMARY KEY)")
        connection.commit()
    finally:
        connection.close()
    output = tmp_path / "out" / "should-not-publish.sqlite"
    output.parent.mkdir(parents=True, exist_ok=True)

    report = create_logical_snapshot(database, output)

    assert report.valid is False
    assert "snapshot-identity-invalid" in report.reason
    assert not output.exists()
    assert not [p.name for p in output.parent.iterdir() if "snapshot-tmp" in p.name]


def test_cli_logical_snapshot_writes_validated_output(tmp_path: Path) -> None:
    source = build_wal_fixture(tmp_path / "source", "legacy")
    output = tmp_path / "out" / "stock_analysis.db"

    completed = subprocess.run(
        [
            sys.executable,
            str(MAIN_PY),
            "--desktop-db-snapshot",
            str(source),
            "--desktop-db-snapshot-output",
            str(output),
            "--desktop-db-identity-report",
            str(tmp_path / "report.json"),
        ],
        cwd=str(MAIN_PY.parent),
        env={"PATH": "/usr/bin:/bin", "ENV_FILE": str(tmp_path / "absent.env")},
        capture_output=True,
        text=True,
        timeout=180,
    )

    assert completed.returncode == 0, completed.stderr
    payload = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
    assert payload["valid"] is True
    assert payload["analysis_history_count"] == 2
    snapshot_report = check_database_identity(output)
    assert snapshot_report.identity_digest == payload["identity_digest"]


def test_logical_snapshot_leaves_no_temporary_sidecar_residue(tmp_path: Path) -> None:
    source = build_wal_fixture(tmp_path / "source", "old-source")
    output = tmp_path / "out" / "stock_analysis.db"

    report = create_logical_snapshot(source, output)

    assert report.valid is True
    tmp_base = output.parent / "stock_analysis.db.snapshot-tmp"
    for suffix in ("", "-wal", "-shm"):
        assert not Path(f"{tmp_base}{suffix}").exists()
    assert not output.with_name(output.name + "-wal").exists()
    assert not output.with_name(output.name + "-shm").exists()


def test_logical_snapshot_rejects_source_equal_to_output(tmp_path: Path) -> None:
    source = build_wal_fixture(tmp_path / "source", "old-source")

    report = create_logical_snapshot(source, source)

    assert report.valid is False
    assert "same-path" in report.reason


def test_logical_snapshot_refuses_to_overwrite_existing_output(tmp_path: Path) -> None:
    source = build_wal_fixture(tmp_path / "source", "old-source")
    output = tmp_path / "out" / "stock_analysis.db"
    output.parent.mkdir(parents=True)
    output.write_bytes(b"pre-existing snapshot")

    report = create_logical_snapshot(source, output)

    assert report.valid is False
    assert "output-exists" in report.reason
    assert file_sha256(output) == sha256(b"pre-existing snapshot").hexdigest()


def test_logical_snapshot_refuses_output_beside_unrelated_wal(tmp_path: Path) -> None:
    source = build_wal_fixture(tmp_path / "source", "old-source")
    output = tmp_path / "out" / "stock_analysis.db"
    output.parent.mkdir(parents=True)
    output.with_name(output.name + "-wal").write_bytes(b"unrelated wal")

    report = create_logical_snapshot(source, output)

    assert report.valid is False
    assert "sidecar" in report.reason
    assert not output.exists()


def test_logical_snapshot_uses_unique_temp_name_and_exclusive_publish(tmp_path: Path) -> None:
    source = build_wal_fixture(tmp_path / "source", "old-source")
    output = tmp_path / "out" / "stock_analysis.db"

    first = create_logical_snapshot(source, output)
    assert first.valid is True
    published_digest = first.identity_digest

    # 输出已确立后重跑必须拒绝，不得覆盖既有独立快照。
    second = create_logical_snapshot(source, output)
    assert second.valid is False
    assert "output-exists" in second.reason
    snapshot_report = check_database_identity(output)
    assert snapshot_report.identity_digest == published_digest
    # 目录中不残留任何 snapshot-tmp 系列文件。
    assert not [p.name for p in output.parent.iterdir() if "snapshot-tmp" in p.name]


def test_logical_snapshot_preserves_source_group_bytes_and_merges_committed_wal(tmp_path: Path) -> None:
    """复审实锤回归：快照前后原始 main/WAL/SHM 字节零改动。

    真实双记录 SQLite 组（main 已 checkpoint 一条 + WAL 一条）：
    ``mode=ro`` 打开原件会在其旁重建/改写 SHM——中央快照入口必须先复制
    私有工作副本、只对副本打开，缺失 SHM 不被创建、过期 SHM 不被改写，
    且两条已提交记录（main+committed WAL）都进快照。
    """
    source = build_wal_fixture(tmp_path / "source", "raw-keep")
    source_wal = source.with_name(source.name + "-wal")
    source_shm = source.with_name(source.name + "-shm")
    main_sha = file_sha256(source)
    wal_sha = file_sha256(source_wal)
    # 过期 SHM 原件：内容任意（真实场景为上次读写残留）。
    source_shm.write_bytes(b"stale-shm-bytes-0123456789abcdef")
    shm_sha = file_sha256(source_shm)
    output = tmp_path / "staging" / "snapshot.db"

    report = create_logical_snapshot(source, output)

    assert report.valid is True
    assert report.analysis_history_count == 2
    # main + 已提交 WAL 两条身份完整进入快照。
    snapshot_report = check_database_identity(output)
    assert snapshot_report.identity_digest == report.identity_digest
    # 原始组字节零改动：main/WAL 不变、过期 SHM 保持原样。
    assert file_sha256(source) == main_sha
    assert file_sha256(source_wal) == wal_sha
    assert file_sha256(source_shm) == shm_sha


def test_logical_snapshot_never_creates_missing_source_shm(tmp_path: Path) -> None:
    """缺失 SHM 的源组在快照后保持缺失，不在源旁新建 sidecar。"""
    source = build_wal_fixture(tmp_path / "source", "no-shm")
    source_shm = source.with_name(source.name + "-shm")
    assert not source_shm.exists()
    main_sha = file_sha256(source)
    output = tmp_path / "staging" / "snapshot.db"

    report = create_logical_snapshot(source, output)

    assert report.valid is True
    assert report.analysis_history_count == 2
    assert not source_shm.exists()
    assert file_sha256(source) == main_sha


def test_logical_snapshot_reports_copy_failure_and_leaves_no_output(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """工作副本复制失败如实报 source-copy-failed，不产出输出、源不动、无临时残留。"""
    source = build_wal_fixture(tmp_path / "source", "copy-fault")
    source_wal = source.with_name(source.name + "-wal")
    main_sha = file_sha256(source)
    pre_fault_wal_sha = file_sha256(source_wal)
    output = tmp_path / "staging" / "snapshot.db"
    output.parent.mkdir(parents=True, exist_ok=True)

    real_copyfile = shutil.copyfile

    def failing_copyfile(src, dst, **kwargs):
        if str(src).endswith("-wal"):
            raise OSError("simulated transient copy fault")
        return real_copyfile(src, dst, **kwargs)

    monkeypatch.setattr(shutil, "copyfile", failing_copyfile)
    report = create_logical_snapshot(source, output)

    assert report.valid is False
    assert "source-copy-failed" in report.reason
    assert not output.exists()
    assert file_sha256(source) == main_sha
    assert file_sha256(source_wal) == pre_fault_wal_sha
    # 不残留 snapshot-tmp 系列临时产物。
    assert not [p.name for p in output.parent.iterdir() if "snapshot-tmp" in p.name]


def test_logical_snapshot_windows_publish_uses_rename_and_keeps_no_clobber(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Windows 发布路径（模拟宿主判定）：Windows 语义 rename 落位、os.link 不被调用。

    exFAT/FAT32 用户目录不支持硬链接；stdlib Windows ``os.rename`` 拒绝
    已存在目标（模拟实现按同语义），保持不覆盖竞态，绝不 ``os.replace``。
    """
    import os as os_module

    source = build_wal_fixture(tmp_path / "source", "win-publish")
    output = tmp_path / "staging" / "snapshot.db"

    calls = {"rename": 0, "link": 0, "replace": 0}
    real_rename = os_module.rename
    real_link = os_module.link
    real_replace = os_module.replace

    def windows_semantics_rename(src, dst):
        calls["rename"] += 1
        if os_module.path.exists(dst):
            raise FileExistsError(17, "File exists", str(dst))
        return real_rename(src, dst)

    def spy_link(src, dst):
        calls["link"] += 1
        return real_link(src, dst)

    def spy_replace(src, dst):
        calls["replace"] += 1
        return real_replace(src, dst)

    monkeypatch.setattr(desktop_db_guard, "_is_windows", lambda: True)
    monkeypatch.setattr(os_module, "rename", windows_semantics_rename)
    monkeypatch.setattr(os_module, "link", spy_link)
    monkeypatch.setattr(os_module, "replace", spy_replace)
    report = create_logical_snapshot(source, output)
    assert report.valid is True
    assert report.analysis_history_count == 2
    assert calls == {"rename": 1, "link": 0, "replace": 0}

    # 已确立输出后重跑必须拒绝（Windows rename 不覆盖语义保持）。
    second = create_logical_snapshot(source, output)
    assert second.valid is False
    assert "output-exists" in second.reason
    snapshot_report = check_database_identity(output)
    assert snapshot_report.identity_digest == report.identity_digest


def test_logical_snapshot_classifies_publish_race_as_output_exists(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """发布竞态（目标在发布瞬间出现）按 output-exists 如实分类，临时产物清空。"""
    import os as os_module

    source = build_wal_fixture(tmp_path / "source", "race")
    output = tmp_path / "staging" / "snapshot.db"
    output.parent.mkdir(parents=True, exist_ok=True)
    raced_bytes = b"raced-in snapshot"

    def forced_race_link(src, dst):
        # 并发对手在发布前抢先占位：link 无论如何都失败（与宿主无关的
        # 确定性强制竞态）。
        output.write_bytes(raced_bytes)
        raise FileExistsError(17, "File exists", str(dst))

    monkeypatch.setattr(os_module, "link", forced_race_link)
    report = create_logical_snapshot(source, output)

    assert report.valid is False
    assert "output-exists" in report.reason
    # 抢先占位的既有输出字节原样保留，未被覆盖。
    assert file_sha256(output) == sha256(raced_bytes).hexdigest()
    # 不残留 snapshot-tmp 系列临时产物。
    assert not [p.name for p in output.parent.iterdir() if "snapshot-tmp" in p.name]


def test_minimal_synthetic_schema_is_invalid(tmp_path: Path) -> None:
    """仅有 (id, query_id) 的合成 schema 不是有效业务库。"""
    database = tmp_path / "stock_analysis.db"
    connection = sqlite3.connect(database)
    try:
        connection.execute(
            "CREATE TABLE analysis_history ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, query_id VARCHAR(64))"
        )
        connection.execute("INSERT INTO analysis_history (query_id) VALUES ('fake')")
        connection.commit()
    finally:
        connection.close()

    report = check_database_identity(database)

    assert report.valid is False
    assert "incomplete-analysis-history-schema" in report.reason
