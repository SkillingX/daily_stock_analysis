# -*- coding: utf-8 -*-
"""Issue #178：三路报告渲染的安装资源根契约。

验证两层行为：

1. 源码 checkout 中普通 / 深研 / 代表性专项（基本面）渲染器输出模板专有正文
   （模板随源码分发的冒烟契约，产物验收标记与模板演进保持同步）。
2. 模拟 PyInstaller onedir 安装布局（templates 位于资源根、不含源码模板树）时，
   三路渲染器从安装资源根渲染成功，且输出跟随资源根内模板变化（探针）——
   证明渲染不依赖源码 checkout fallback。

三路覆盖三种模板解析代码形态：
- ``report_renderer``：配置相对路径（config.report_templates_dir）；
- ``fundamentals_service``（sector/financial 同构）：硬编码 ``Path(__file__)`` 上三级；
- ``deep_research_dims.render``：``os.path`` 上三级模块常量。
"""

import shutil
from pathlib import Path

import pytest

from src.analyzer import AnalysisResult

REPO_ROOT = Path(__file__).resolve().parents[1]

PROBE = "安装资源根渲染探针"

_ORDINARY_MARKERS = ("普通验收样本", "模板宏验收行情", "123.45")
_RESEARCH_MARKERS = ("深研验收样本", "深研部分模板资料", "已取得的资料")
_FUNDAMENTALS_MARKERS = ("专项验收样本", "主营分产品明细", "供应商正常无覆盖")

_PROBE_TEMPLATES = (
    "report_markdown.j2",
    "deep_research_report_v2.j2",
    "fundamentals_report.j2",
)


def _ordinary_result() -> AnalysisResult:
    row = AnalysisResult(
        code="600519",
        name="普通验收样本",
        sentiment_score=55,
        analysis_summary="普通报告验收正文",
        trend_prediction="震荡",
        operation_advice="观望",
        report_language="zh",
    )
    row.market_snapshot = {"price": 123.45, "close": 123.30, "source": "模板宏验收行情"}
    return row


def _research_markdown() -> str:
    from src.deep_research_dims.render import build_view, render_markdown
    from src.schemas.deep_research_dims import DIM_IDS, DIM_MODELS

    dims = {key: DIM_MODELS[key]() for key in DIM_IDS}
    view = build_view("深研验收样本", "600519", "2026-12-17", [], dims, [])
    view["retained_facts"] = {"technical": [{
        "label": "深研部分模板资料", "value": "123", "unit": "元",
        "source": "隔离测试行情", "period": "2026-12-17", "qualification": "仅用于产物验收",
    }]}
    return render_markdown(view)


def _fundamentals_markdown() -> str:
    from src.services.fundamentals_service import _render_markdown

    business = {
        "narrative": "专项报告验收正文",
        "product_segments": {
            "items": [], "disclosed_at": "2026-12-17", "no_data_periods": ["2026-09-30"],
        },
    }
    return _render_markdown("专项验收样本", "600519", "2026-12-17", {"business": business})


def _assert_rendered(markdown: str | None, markers: tuple[str, ...]) -> str:
    assert markdown, "renderer returned empty output"
    missing = [marker for marker in markers if marker not in markdown]
    assert not missing, f"template-owned markers missing from render output: {missing}"
    return markdown


def test_source_checkout_renders_three_report_kinds() -> None:
    """源码 checkout 中三路渲染器输出模板专有中文正文。"""
    from src.services.report_renderer import render

    ordinary = _assert_rendered(
        render("markdown", [_ordinary_result()], report_date="2026-12-17"),
        _ORDINARY_MARKERS,
    )
    assert "安装资源根渲染探针" not in ordinary
    _assert_rendered(_research_markdown(), _RESEARCH_MARKERS)
    _assert_rendered(_fundamentals_markdown(), _FUNDAMENTALS_MARKERS)


@pytest.fixture()
def frozen_resource_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """模拟 PyInstaller onedir 安装布局：_internal 下仅有资源副本，无源码模板树。"""
    internal = tmp_path / "_internal"
    shutil.copytree(REPO_ROOT / "templates", internal / "templates")
    for template in _PROBE_TEMPLATES:
        path = internal / "templates" / template
        path.write_text(f"{PROBE}\n{path.read_text(encoding='utf-8')}", encoding="utf-8")

    fake_pkg = internal / "src" / "services"
    fake_pkg.mkdir(parents=True)
    import importlib

    for module_name, filename in (
        ("src.services.report_renderer", "report_renderer.py"),
        ("src.services.fundamentals_service", "fundamentals_service.py"),
    ):
        fake_file = fake_pkg / filename
        fake_file.write_text("", encoding="utf-8")
        monkeypatch.setattr(
            importlib.import_module(module_name), "__file__", str(fake_file)
        )
    monkeypatch.setattr(
        importlib.import_module("src.deep_research_dims.render"),
        "_TEMPLATE_DIR",
        str(internal / "templates"),
    )

    from src.config import get_config

    monkeypatch.setattr(get_config(), "report_templates_dir", "templates", raising=False)
    return internal


def test_frozen_resource_root_renders_ordinary_report(frozen_resource_root: Path) -> None:
    """普通报告从安装资源根渲染：探针与模板宏正文均来自 _internal/templates。"""
    assert (frozen_resource_root / "templates" / "report_markdown.j2").is_file()
    assert not (frozen_resource_root / "templates" / "src").exists()

    from src.services.report_renderer import render

    markdown = _assert_rendered(
        render("markdown", [_ordinary_result()], report_date="2026-12-17"),
        _ORDINARY_MARKERS,
    )
    assert PROBE in markdown
    source_probe_absent = all(
        PROBE not in (REPO_ROOT / "templates" / name).read_text(encoding="utf-8")
        for name in _PROBE_TEMPLATES
    )
    assert source_probe_absent, "probe must exist only in the frozen resource root"


def test_frozen_resource_root_renders_research_report(frozen_resource_root: Path) -> None:
    """深研报告从安装资源根渲染：多级 include（retained_facts/event_plans 等）完整。"""
    assert (frozen_resource_root / "templates" / "deep_research_report_v2.j2").is_file()
    markdown = _assert_rendered(_research_markdown(), _RESEARCH_MARKERS)
    assert PROBE in markdown


def test_frozen_resource_root_renders_fundamentals_report(frozen_resource_root: Path) -> None:
    """代表性专项从安装资源根渲染：include 子模板（product_segments 等）完整。"""
    assert (frozen_resource_root / "templates" / "product_segments.j2").is_file()
    markdown = _assert_rendered(_fundamentals_markdown(), _FUNDAMENTALS_MARKERS)
    assert PROBE in markdown
