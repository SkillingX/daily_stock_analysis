# -*- coding: utf-8 -*-
"""离线 pytest 分片插件（显式加载，零新增依赖）。

CI 用法（四片并行）：
    python -m pytest -p scripts.pytest_shards --dsa-shard N --dsa-shards 4

- 分组发生在 ``-m`` / ``-k`` 过滤之后的 items 上（wrapper hook），因此标记
  过滤仍只在 setup.cfg addopts 一处；分片自身不做标记过滤。
- 以测试文件为分片单位，保留文件内用例顺序；非本片 items 经
  ``pytest_deselected`` 移除，不计入失败。
- 权重：热点文件用历史耗时秒数；其余按用例数 × SECONDS_PER_CASE 估计
  （下限 MIN_FILE_WEIGHT），新增用例/文件自动参与，无需登记。
- 分片正确性核对：分别以四个 ``--dsa-shard`` 跑 ``--collect-only -q``，
  其 node ID 并集应等于默认收集、交集为空。
- 不带 ``--dsa-shard`` 运行时插件不做任何事；未用 ``-p`` 加载时无影响。
"""
from __future__ import annotations

from collections import Counter
from typing import Dict, Iterator, List, Tuple

import pytest

# 热点文件 → #126 离线门禁日志中按相邻用例间隔归属的文件耗时秒数
# （timings-from-gh.py，总计约 1927s；已剔除改为显式联网 opt-in 的 BTC
# 用例所在文件）。本轮出站修复后，财务评分、周线渲染、回测补数等热点
# 真实耗时会下降；以每片 JUnit 与 --durations 慢项报表迭代本表，不在
# 此登记完整文件清单。
HOT_WEIGHTS: Dict[str, float] = {
    "tests/test_ifind_choice_integration.py": 126.4,
    "tests/test_model_concurrency.py": 109.0,
    "tests/test_issue64_no_target_mode.py": 88.4,
    "tests/test_sector_report_api_v2.py": 72.3,
    "tests/test_ifind_primary_migration.py": 60.0,
    "tests/test_backtest_service.py": 57.0,
    "tests/test_md2pdf.py": 55.2,
    "tests/test_issue125_specialty_link.py": 53.1,
    "tests/test_issue68_intel_market_contract.py": 52.0,
    "tests/test_issue50_choice_budget.py": 48.6,
    "tests/test_issue66_scheduler_stop.py": 45.5,
    "tests/test_choice_annual_reports.py": 39.9,
    "tests/test_issue64_scoring_v22_contract.py": 37.9,
    "tests/test_agent_stream_lifecycle.py": 36.9,
    "tests/test_financial_metric_identity.py": 33.9,
}
SECONDS_PER_CASE = 0.06
MIN_FILE_WEIGHT = 1.0


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup("dsa-shards")
    group.addoption("--dsa-shard", type=int, default=None, help="1-based shard index to run")
    group.addoption("--dsa-shards", type=int, default=4, help="total number of shards (default 4)")


def pytest_configure(config: pytest.Config) -> None:
    shard = config.getoption("--dsa-shard")
    shards = config.getoption("--dsa-shards")
    if shard is None:
        return
    if shards < 1:
        raise pytest.UsageError(f"--dsa-shards must be >= 1, got {shards}")
    if not 1 <= shard <= shards:
        raise pytest.UsageError(f"--dsa-shard must be within [1, {shards}], got {shard}")


def assign_shards(
    counts: Dict[str, int], shards: int
) -> Tuple[List[List[str]], List[float]]:
    """Deterministic LPT packing: heaviest file first, ties by path;
    place each file into the currently lightest bucket (ties by index)."""
    entries = []
    for rel, n in counts.items():
        weight = HOT_WEIGHTS.get(rel, max(n * SECONDS_PER_CASE, MIN_FILE_WEIGHT))
        entries.append((weight, rel, n))
    entries.sort(key=lambda entry: (-entry[0], entry[1]))
    totals = [0.0] * shards
    buckets: List[List[str]] = [[] for _ in range(shards)]
    for weight, rel, _n in entries:
        target = min(range(shards), key=lambda i: (totals[i], i))
        totals[target] += weight
        buckets[target].append(rel)
    return buckets, totals


@pytest.hookimpl(wrapper=True)
def pytest_collection_modifyitems(
    session: pytest.Session, config: pytest.Config, items: List[pytest.Item]
) -> Iterator[None]:
    yield  # 前序 hook（含 pytest -m / -k 过滤）已修改完 items

    shard = config.getoption("--dsa-shard")
    if shard is None:
        return
    shards = config.getoption("--dsa-shards")

    rootpath = config.rootpath
    counts: Counter[str] = Counter()
    for item in items:
        counts[item.path.relative_to(rootpath).as_posix()] += 1

    buckets, _totals = assign_shards(counts, shards)
    selected = set(buckets[shard - 1])
    deselected = [item for item in items if item.path.relative_to(rootpath).as_posix() not in selected]
    if deselected:
        config.hook.pytest_deselected(items=deselected)
        items[:] = [item for item in items if item.path.relative_to(rootpath).as_posix() in selected]
