"""scripts/deploy-all.sh 验证阶段回归。

在临时目录复制真实脚本，用桩替换 Git / npm / pip / curl / pgrep / nohup 后以子进程运行，
核对退出码、Markdown 报告完整性与终端输出一致性；不触发真实部署或服务重启。
"""

import os
import shutil
import subprocess
from collections.abc import Mapping
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "deploy-all.sh"
BASE_URL = "http://e2e.test"
# 脚本中的"今天"由 date 桩固定，避免跨午夜时用例与脚本的日期不一致
TODAY = "2026-12-14"
HISTORY_PATH = "/api/v1/history?limit=20"
MONTH_STATS_PATH = "/api/v1/history?start_date=2026-12-01&limit=100"

# 规则：路径 → (curl 退出码, HTTP 状态, 响应体)；未命中的 URL 返回 404（curl 带 -f 时非零退出）
Response = tuple[int, str, str]
HEALTHY: dict[str, Response] = {
    "/": (0, "200", "<html>ok</html>"),
    "/docs": (0, "200", "<html>ok</html>"),
    "/health": (0, "200", '{"status":"ok"}'),
    "/api/health": (0, "200", '{"status":"ok"}'),
    "/api/v1/analysis/tasks": (
        0,
        "200",
        '{"total":1,"pending":0,"processing":0,"tasks":[{"task_id":"t1"}]}',
    ),
    "/api/v1/agent/models": (0, "200", '{"models":[{"id":"secret-model-a"},{"id":"secret-model-b"}]}'),
    "/api/v1/alerts/rules": (0, "200", '{"items":[],"total":0,"page":1,"page_size":20}'),
    "/api/v1/agent/skills": (0, "200", '{"skills":[{"id":"s1"}],"default_skill_id":"s1"}'),
    HISTORY_PATH: (0, "200", '{"items":[{"id":1}],"total":7,"page":1,"limit":20}'),
    MONTH_STATS_PATH: (0, "200", '{"items":[],"total":7,"page":1,"limit":100}'),
}
HEALTHY_LOG = (
    f"{TODAY} 09:30:00 INFO 定时任务 开始执行 {TODAY} 自选股分析\n"
    f"{TODAY} 09:30:05 INFO 下次执行时间: 2026-12-15 09:30:00\n"
)

STUBS = {
    # 旧 Web 进程 pgrep 恒为空 → kill 分支永不执行；仅 --schedule 模式按 STUB_SCHED_PID 返回
    "pgrep": r'''#!/usr/bin/env bash
case "$*" in
    *--schedule*) echo "${STUB_SCHED_PID:-}"; [ -n "${STUB_SCHED_PID:-}" ] ;;
    *) exit 1 ;;
esac
''',
    "curl": r'''#!/usr/bin/env bash
# 逐行读取 STUB_CURL_RULES(pattern<TAB>rc<TAB>http<TAB>body)，首个 glob 命中 URL 的规则生效；
# 启动就绪探测固定放行 http://localhost:8000/health；其余未命中的 URL 按真实语义返回 404（带 -f 时以 22 退出）
url="${!#}"
if [ "$url" = "http://localhost:8000/health" ]; then printf '\n200'; exit 0; fi
while IFS=$'\t' read -r pat rc http body; do
    [ -n "$pat" ] || continue
    if [[ "$url" == "$pat" ]]; then printf '%s\n%s' "$body" "$http"; exit "$rc"; fi
done < "$STUB_CURL_RULES"
for arg in "$@"; do
    [[ "$arg" == -* && "$arg" != --* && "$arg" == *f* ]] && exit 22
done
printf '\n404'
''',
    # 固定"今天"为 2026-12-14，报告时间戳同样固定
    "date": '''#!/usr/bin/env bash
case "$1" in
    +%Y-%m) echo 2026-12 ;;
    +%Y-%m-%d) echo 2026-12-14 ;;
    *) echo "2026-12-14 10:00" ;;
esac
''',
    "git": r'''#!/usr/bin/env bash
case "$1" in
    remote) echo https://example.invalid/repo.git ;;
    rev-parse) echo 0123456789abcdef0123456789abcdef01234567 ;;
    *) exit 0 ;;
esac
''',
    "npm": "#!/usr/bin/env bash\nexit 0\n",
    "pip": "#!/usr/bin/env bash\nexit 0\n",
    "nohup": "#!/usr/bin/env bash\nexit 0\n",
}

REQUIRED = ("首页", "API文档", "health", "api/health", "任务列表", "模型配置", "告警规则", "策略技能")
OPTIONAL = ("历史记录", "当月历史统计")
OBSERVED = ("Scheduler进程", "今日调度触发", "下次调度时间")

DeployResult = tuple[int, str, str]


def run_deploy(
    tmp_path: Path,
    overrides: Mapping[str, Response] | None = None,
    *,
    sched_pid: str = "4242",
    log: str | None = HEALTHY_LOG,
) -> DeployResult:
    """在临时目录运行真实脚本，返回 (退出码, 终端输出, 报告正文)。"""
    (tmp_path / "scripts").mkdir()
    shutil.copy2(SCRIPT, tmp_path / "scripts" / "deploy-all.sh")
    (tmp_path / "venv" / "bin").mkdir(parents=True)
    (tmp_path / "venv" / "bin" / "activate").write_text("", encoding="utf-8")
    if log is not None:
        (tmp_path / "logs").mkdir()
        (tmp_path / "logs" / "scheduler_stdout.log").write_text(log, encoding="utf-8")

    stubs = tmp_path / "stubs"
    stubs.mkdir()
    for name, content in STUBS.items():
        path = stubs / name
        path.write_text(content, encoding="utf-8")
        path.chmod(0o755)
    rules = tmp_path / "curl-rules.tsv"
    rules.write_text(
        "".join(
            f"{BASE_URL}{path}\t{rc}\t{http}\t{body}\n"
            for path, (rc, http, body) in {**HEALTHY, **(overrides or {})}.items()
        ),
        encoding="utf-8",
    )

    env = {
        **os.environ,
        "PATH": f"{stubs}:{os.environ['PATH']}",
        "DEPLOY_BASE_URL": BASE_URL,
        "STUB_CURL_RULES": str(rules),
        "STUB_SCHED_PID": sched_pid,
    }
    proc = subprocess.run(
        ["bash", "scripts/deploy-all.sh"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    report = (tmp_path / "e2e_deployment_test_report.md").read_text(encoding="utf-8")
    return proc.returncode, proc.stdout, report


def rows(report: str, kind: str) -> dict[str, tuple[str, str]]:
    """解析报告表格中指定类型的行：检查项 → (状态, 详情)。"""
    parsed = {}
    for line in report.splitlines():
        cells = [c.strip() for c in line.strip("|").split(" | ")]
        if line.startswith("|") and cells[0] == kind:
            parsed[cells[1]] = (cells[3], cells[4])
    return parsed


def assert_consistent(result: DeployResult, code: int, passed: int, skipped: int) -> str:
    """核对退出码、13 行检查完整性、汇总计算与终端/报告逐行一致，返回报告正文。"""
    actual_code, stdout, report = result
    assert actual_code == code
    assert report.startswith("# Daily Stock Analysis 部署测试报告")
    assert "## 5. 访问信息" in report, "必检失败时报告仍需完整写到最后一节"
    table = {kind: rows(report, kind) for kind in ("必检", "可选", "观测")}
    assert tuple(table["必检"]) == REQUIRED
    assert tuple(table["可选"]) == OPTIONAL
    assert tuple(table["观测"]) == OBSERVED
    for kind_rows in table.values():
        for name, (_, detail) in kind_rows.items():
            assert f"{name} → {detail}" in stdout, f"终端缺少与报告一致的 {name} 结果"
    # 汇总按报告中的实际结果计算
    statuses = [status for status, _ in table["必检"].values()]
    assert all(status in ("✅", "❌") for status in statuses)
    assert statuses.count("✅") == passed
    assert statuses.count("❌") == 8 - passed
    assert f"**必检通过: {passed}/8**" in report
    assert f"可选检查跳过 {skipped} 项" in report
    verdict = "必检项全部通过" if code == 0 else f"必检项失败 {8 - passed} 项"
    assert f"**综合评估: {'✅' if code == 0 else '❌'} {verdict}（{passed}/8）**" in report
    assert f"部署验证: 必检通过 {passed}/8" in stdout
    assert f"可选跳过 {skipped} 项" in stdout
    return report


def test_deploy_script_has_valid_shell_syntax() -> None:
    subprocess.run(["bash", "-n", str(SCRIPT)], check=True)


def test_healthy_deployment_exits_zero(tmp_path: Path) -> None:
    code, stdout, report = run_deploy(tmp_path)

    assert_consistent((code, stdout, report), code=0, passed=8, skipped=0)
    assert all(status == "✅" for status, _ in rows(report, "可选").values())
    assert rows(report, "必检")["模型配置"] == ("✅", "models=2")
    assert rows(report, "必检")["任务列表"] == ("✅", "total=1, tasks=1")
    assert rows(report, "可选")["历史记录"] == ("✅", "items=1, total=7")
    assert rows(report, "可选")["当月历史统计"] == ("✅", "items=0, total=7")
    assert rows(report, "观测") == {
        "Scheduler进程": ("✅", "运行中 PID=4242"),
        "今日调度触发": ("✅", "已触发 09:30:00"),
        "下次调度时间": ("✅", "2026-12-15 09:30:00"),
    }
    # 不输出完整模型配置，只输出条数摘要
    assert "secret-model" not in stdout + report
    # 保留现有 URL 配置：报告中的目标列使用 DEPLOY_BASE_URL
    assert f"| 首页 | {BASE_URL}/ | ✅ | HTTP 200 |" in report


def test_empty_model_and_skill_lists_are_valid(tmp_path: Path) -> None:
    code, stdout, report = run_deploy(
        tmp_path,
        {
            "/api/v1/agent/models": (0, "200", '{"models":[]}'),
            "/api/v1/agent/skills": (0, "200", '{"skills":[],"default_skill_id":""}'),
            "/api/v1/analysis/tasks": (
                0,
                "200",
                '{"total":0,"pending":0,"processing":0,"tasks":[]}',
            ),
        },
    )

    assert_consistent((code, stdout, report), code=0, passed=8, skipped=0)
    assert rows(report, "必检")["模型配置"] == ("✅", "models=0")
    assert rows(report, "必检")["策略技能"] == ("✅", "skills=0")
    assert rows(report, "必检")["任务列表"] == ("✅", "total=0, tasks=0")


@pytest.mark.parametrize(
    ("overrides", "name", "detail"),
    [
        ({"/": (0, "503", "")}, "首页", "HTTP 503(期望 200)"),
        ({"/api/v1/agent/skills": (28, "000", "")}, "策略技能", "curl 退出码 28"),
        (
            {"/api/v1/agent/models": (0, "401", '{"detail":"Not authenticated"}')},
            "模型配置",
            "HTTP 401(期望 200)，鉴权失败",
        ),
        ({"/health": (0, "200", "<html>not json</html>")}, "health", "JSON 解析失败"),
        ({"/api/v1/agent/models": (0, "200", '{"models":"gpt"}')}, "模型配置", "载荷异常: models=str(期望 list)"),
        ({"/api/v1/alerts/rules": (0, "200", '{"items":[]}')}, "告警规则", "载荷异常: total=NoneType(期望 int)"),
        ({"/api/v1/analysis/tasks": (0, "200", '{"total":0}')}, "任务列表", "载荷异常: tasks=NoneType(期望 list)"),
        ({"/api/v1/alerts/rules": (0, "200", '{"total":0}')}, "告警规则", "载荷异常: items=NoneType(期望 list)"),
        ({"/api/v1/agent/skills": (0, "200", "[]")}, "策略技能", "载荷不是 JSON 对象"),
    ],
    ids=[
        "home_503",
        "timeout",
        "auth_rejected",
        "bad_json",
        "bad_shape",
        "missing_field",
        "tasks_missing_list",
        "rules_missing_list",
        "json_array",
    ],
)
def test_required_failure_still_completes_report_and_exits_nonzero(
    tmp_path: Path, overrides: dict[str, Response], name: str, detail: str
) -> None:
    code, stdout, report = run_deploy(tmp_path, overrides)

    assert_consistent((code, stdout, report), code=1, passed=7, skipped=0)
    required = rows(report, "必检")
    assert required[name] == ("❌", detail)
    assert sum(1 for status, _ in required.values() if status == "✅") == 7
    # 其余必检项在失败之后仍然执行完成
    assert all(status == "✅" for status, _ in rows(report, "可选").values())
    # 只输出验证结果，不回显响应体（鉴权详情、模型配置等）
    assert "Not authenticated" not in stdout + report
    assert "secret-model" not in stdout + report


@pytest.mark.parametrize(
    ("overrides", "name", "detail"),
    [
        ({HISTORY_PATH: (28, "000", "")}, "历史记录", "跳过：curl 退出码 28"),
        (
            {MONTH_STATS_PATH: (0, "200", '{"items":"x","total":3}')},
            "当月历史统计",
            "跳过：载荷异常: items=str(期望 list)",
        ),
    ],
    ids=["history_timeout", "month_stats_bad_payload"],
)
def test_optional_history_failure_is_skipped(
    tmp_path: Path, overrides: dict[str, Response], name: str, detail: str
) -> None:
    code, stdout, report = run_deploy(tmp_path, overrides)

    assert_consistent((code, stdout, report), code=0, passed=8, skipped=1)
    optional = rows(report, "可选")
    assert optional[name] == ("⚠️", detail)
    assert sum(1 for status, _ in optional.values() if status == "✅") == 1


def test_both_optional_history_failures_are_skipped(tmp_path: Path) -> None:
    code, stdout, report = run_deploy(
        tmp_path, {HISTORY_PATH: (0, "503", ""), MONTH_STATS_PATH: (28, "000", "")}
    )

    assert_consistent((code, stdout, report), code=0, passed=8, skipped=2)
    assert rows(report, "可选") == {
        "历史记录": ("⚠️", "跳过：HTTP 503(期望 200)"),
        "当月历史统计": ("⚠️", "跳过：curl 退出码 28"),
    }


@pytest.mark.parametrize(
    ("sched_pid", "log", "expected"),
    [
        ("", None, {
            "Scheduler进程": ("⚠️", "未检测到进程，状态未知"),
            "今日调度触发": ("⚠️", "日志缺失，未知"),
            "下次调度时间": ("⚠️", "日志缺失，未知"),
        }),
        ("4242", None, {
            "Scheduler进程": ("✅", "运行中 PID=4242"),
            "今日调度触发": ("⚠️", "日志缺失，未知"),
            "下次调度时间": ("⚠️", "日志缺失，未知"),
        }),
        (
            "4242",
            "2020-01-01 09:30:00 INFO 下次执行时间: 2020-01-02 09:30:00\n"
            f"{TODAY} 09:30:00 INFO 定时任务 开始执行 {TODAY}\n"
            f"{TODAY} 09:30:05 INFO 下次执行时间: 未设置\n",
            {
            "Scheduler进程": ("✅", "运行中 PID=4242"),
            "今日调度触发": ("✅", "已触发 09:30:00"),
            "下次调度时间": ("⚠️", "日志无下次执行时间，未知"),
        }),
        ("4242", "2020-01-01 09:30:00 INFO 下次执行时间: 2020-01-02 09:30:00\n", {
            "Scheduler进程": ("✅", "运行中 PID=4242"),
            "今日调度触发": ("⚠️", "无今日触发记录（可能为非交易日）"),
            "下次调度时间": ("✅", "2020-01-02 09:30:00"),
        }),
        # 多 PID 必须渲染在同一物理行：rows() 逐行解析，被换行拆开时详情会缺少第二个 PID
        ("4242\n4243", HEALTHY_LOG, {
            "Scheduler进程": ("✅", "运行中 PID=4242, 4243"),
            "今日调度触发": ("✅", "已触发 09:30:00"),
            "下次调度时间": ("✅", "2026-12-15 09:30:00"),
        }),
        # 进程未运行时今日触发记录仍保留，但旧日志里的下次执行时间不能记为绿色
        ("", HEALTHY_LOG, {
            "Scheduler进程": ("⚠️", "未检测到进程，状态未知"),
            "今日调度触发": ("✅", "已触发 09:30:00"),
            "下次调度时间": ("⚠️", "进程未运行，日志下次执行时间不可作为依据，未知"),
        }),
    ],
    ids=[
        "scheduler_absent",
        "pid_without_logs",
        "log_without_next",
        "log_without_today_trigger",
        "multiple_pids",
        "no_pid_stale_next_time",
    ],
)
def test_scheduler_evidence_gaps_are_observed_not_fatal(
    tmp_path: Path, sched_pid: str, log: str | None, expected: dict[str, tuple[str, str]]
) -> None:
    code, stdout, report = run_deploy(tmp_path, sched_pid=sched_pid, log=log)

    assert_consistent((code, stdout, report), code=0, passed=8, skipped=0)
    assert rows(report, "观测") == expected
    # 缺少调度证据时不声称调度健康
    assert "调度状态" not in report
    assert "调度健康" not in report
