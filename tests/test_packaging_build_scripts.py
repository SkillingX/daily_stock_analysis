# -*- coding: utf-8 -*-
"""Validation tests for backend packaging scripts."""

import re
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]

SHARED_HIDDEN_IMPORTS_FILE = "pyinstaller-hidden-imports.txt"


def _read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _read_hidden_import_modules(path: Path) -> list[str]:
    modules = []
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.rstrip("\r")
        if not stripped or stripped.startswith("#"):
            continue
        modules.append(stripped)
    return modules


def test_windows_backend_build_script_collects_alphasift_adapter() -> None:
    script = _read_text(REPO_ROOT / "scripts" / "build-backend.ps1")
    main_py = _read_text(REPO_ROOT / "main.py")

    assert "Checking AlphaSift adapter availability" in script
    assert "import alphasift.dsa_adapter" in script
    assert "--collect-all" in script
    assert "alphasift.dsa_adapter" in script
    assert "hiddenImports" in script
    assert "Verifying packaged AlphaSift importability" in script
    assert "DSA_PACKAGED_ALPHASIFT_IMPORT_PROBE" in script
    assert "Start-Process -FilePath $packagedEntry -Wait -PassThru" in script
    assert "$probeProcess.ExitCode" in script
    assert "& $packagedEntry" not in script
    assert "Packaged backend cannot import alphasift.dsa_adapter" in script
    assert "DSA_PACKAGED_ALPHASIFT_IMPORT_PROBE" in main_py
    assert 'importlib.import_module("alphasift.dsa_adapter")' in main_py


def test_macos_backend_build_script_collects_alphasift_adapter() -> None:
    script = _read_text(REPO_ROOT / "scripts" / "build-backend-macos.sh")
    main_py = _read_text(REPO_ROOT / "main.py")

    assert "Checking AlphaSift adapter availability..." in script
    assert "import alphasift.dsa_adapter" in script
    assert "--collect-all" in script
    assert "cmd+=(\"--collect-all\" \"alphasift\")" in script
    assert "packaged_entry=\"${packaged_root}/stock_analysis\"" in script
    assert "--help" in script
    assert "DSA_PACKAGED_ALPHASIFT_IMPORT_PROBE=1" in script
    assert "alphasift-packaged-import.log" in script
    assert "PathFinder.find_spec(" not in script
    assert "zipfile" not in script
    assert 'normalized.startswith("alphasift/dsa_adapter.")' not in script
    assert "DSA_PACKAGED_ALPHASIFT_IMPORT_PROBE" in main_py
    assert 'importlib.import_module("alphasift.dsa_adapter")' in main_py


def test_shared_hidden_import_list_file_is_well_formed() -> None:
    list_path = REPO_ROOT / "scripts" / SHARED_HIDDEN_IMPORTS_FILE
    modules = _read_hidden_import_modules(list_path)

    assert modules
    assert len(modules) == len(set(modules))
    for module in modules:
        assert module == module.strip()
        assert not module.startswith(("'", '"'))
    for expected in (
        "multipart.multipart",
        "tiktoken_ext.openai_public",
        "api.v1.endpoints.alphasift",
        "alphasift.dsa_adapter",
        "src.services.task_queue",
        "uvicorn.lifespan.on",
    ):
        assert expected in modules


def test_docker_image_ships_templates_directory() -> None:
    """Issue #178：Docker 镜像必须携带 templates/，容器内 Jinja 渲染不依赖源码挂载。"""
    dockerfile = _read_text(REPO_ROOT / "docker" / "Dockerfile")

    copy_lines = [
        line.strip()
        for line in dockerfile.splitlines()
        if line.strip().startswith("COPY ")
    ]
    assert "COPY templates/ ./templates/" in copy_lines


def test_macos_backend_build_script_packages_templates() -> None:
    """Issue #178：macOS PyInstaller 打包必须携带 templates 并做打包后校验。"""
    script = _read_text(REPO_ROOT / "scripts" / "build-backend-macos.sh")

    assert '--add-data "templates:templates"' in script
    assert "Verifying packaged report templates..." in script
    assert "packaged templates directory not found" in script
    assert "packaged templates count mismatch" in script


def test_windows_backend_build_script_packages_templates() -> None:
    """Issue #178：Windows PyInstaller 打包必须携带 templates 并做打包后校验。"""
    script = _read_text(REPO_ROOT / "scripts" / "build-backend.ps1")

    assert "'--add-data', 'templates;templates'," in script
    assert "Verifying packaged report templates..." in script
    assert "Packaged templates directory not found" in script
    assert "Packaged templates count mismatch" in script


def test_desktop_bundle_carries_whole_packaged_backend_tree() -> None:
    """Issue #178：electron-builder extraResources 整树拷贝打包后端，templates 随 backend 进入桌面包。"""
    package_json = _read_text(REPO_ROOT / "apps" / "dsa-desktop" / "package.json")

    assert '"../../dist/backend/stock_analysis"' in package_json


SENSITIVE_ENV_EXAMPLE_VARS = ("TUSHARE_TOKEN",)

# 与 src/services/system_config_service.py 同款注释赋值识别（#\s* 前导、export\s+、键名引号）。
_ENV_EXAMPLE_COMMENTED_ASSIGNMENT_RE = re.compile(
    r"^\s*#\s*(?:export\s+)?[\"']?([A-Za-z_][A-Za-z0-9_]*)[\"']?\s*="
)

# 畸形 span（裸行、未闭合引号等进入 dotenv error）的疑似赋值形态。
_ENV_EXAMPLE_SUSPECT_ASSIGNMENT_RE = re.compile(
    r"^\s*(?:export\s+)?[\"']?([A-Za-z_][A-Za-z0-9_]*)[\"']?\s*="
)


def _env_example_sensitive_violations(text: str) -> list[str]:
    """复用仓库既有 dotenv 解析能力（system_config_service 同款
    ``dotenv.parser.parse_stream``）逐 binding 检查 .env.example 中敏感赋值，
    返回违规变量名列表（不返回任何值，供断言固定文案消费）。

    - 激活赋值逐条判定：dotenv 自身处理 ``export``（含 TAB 分隔）与键名引号
      （剥离后大小写不敏感），值已剥外层引号与未引号值的行内注释；
      重复赋值逐条检查，任一条非空即违规，不按最后一次赋值覆盖聚合。
    - 注释块逐行用同款注释赋值正则锁定敏感键，去掉一层注释符后交回 dotenv
      同源解析取值；注释赋值同样必须空值。
    - 畸形 span（未闭合引号等）：疑似敏感赋值形态无法证明为空 → fail-closed
      记违规；纯文档行（无赋值 ``=``）不构成违规。
    """
    from io import StringIO

    from dotenv.parser import parse_stream

    violations: list[str] = []
    for binding in parse_stream(StringIO(text)):
        if binding.error:
            match = _ENV_EXAMPLE_SUSPECT_ASSIGNMENT_RE.match(binding.original.string)
            if match and match.group(1).upper() in SENSITIVE_ENV_EXAMPLE_VARS:
                violations.append(match.group(1).upper())
            continue
        if binding.key is not None:
            key_token = str(binding.key).strip().strip("\"'").upper()
            if key_token in SENSITIVE_ENV_EXAMPLE_VARS and str(binding.value or "").strip():
                violations.append(key_token)
            continue
        for line in binding.original.string.split("\n"):
            comment_match = _ENV_EXAMPLE_COMMENTED_ASSIGNMENT_RE.match(line)
            if not comment_match or comment_match.group(1).upper() not in SENSITIVE_ENV_EXAMPLE_VARS:
                continue
            # 去掉一层前导注释符（正则已确认是注释赋值行），剩余文本交回
            # dotenv 同源解析，export/引号/行内注释语义与激活赋值一致。
            uncommented = line.lstrip()[1:]
            for sub in parse_stream(StringIO(uncommented)):
                if sub.error:
                    violations.append(comment_match.group(1).upper())
                    break
                if sub.key is None:
                    continue
                key_token = str(sub.key).strip().strip("\"'").upper()
                if key_token == comment_match.group(1).upper() and str(sub.value or "").strip():
                    violations.append(key_token)
                    break
    return list(dict.fromkeys(violations))


def test_env_example_guard_detects_commented_and_export_assignments() -> None:
    """合成例（不抄任何历史值）：守卫必须识别注释层、export（含 TAB）、引号键、
    重复赋值与畸形形态下的非空敏感赋值；空值（含引号）继续允许。"""
    synthetic = "synthetic-sample-secret"
    violating = (
        f"TUSHARE_TOKEN={synthetic}",
        f"# TUSHARE_TOKEN={synthetic}",
        f"#TUSHARE_TOKEN={synthetic}",
        f"  # TUSHARE_TOKEN={synthetic}",
        f"export TUSHARE_TOKEN={synthetic}",
        # dotenv 把 export 后跟 TAB 的赋值解析为激活值（复审合成例确认）。
        "export\tTUSHARE_TOKEN=synthetic",
        "# export\tTUSHARE_TOKEN=synthetic",
        # dotenv 剥离键名引号后按 TUSHARE_TOKEN 激活（复审合成例确认）。
        "'TUSHARE_TOKEN'=synthetic",
        "# 'TUSHARE_TOKEN'=synthetic",
        f"#TUSHARE_TOKEN= {synthetic}  # 行内注释",
        # 重复赋值任一条含值即违规，不按最后一次赋值覆盖聚合。
        f"TUSHARE_TOKEN=\nTUSHARE_TOKEN={synthetic}",
        f"TUSHARE_TOKEN={synthetic}\nTUSHARE_TOKEN=",
        # 畸形赋值（未闭合引号）无法证明为空 → fail-closed 记违规。
        'TUSHARE_TOKEN="unclosed',
    )
    for text in violating:
        violations = _env_example_sensitive_violations(text)
        assert violations == ["TUSHARE_TOKEN"], f"guard missed: {text!r} -> {violations}"
    allowed = (
        "",
        "# 数据源配置",
        "TUSHARE_TOKEN=",
        "# TUSHARE_TOKEN=",
        "export TUSHARE_TOKEN=",
        "export\tTUSHARE_TOKEN=",
        "# export TUSHARE_TOKEN=",
        "TUSHARE_TOKEN=''",
        'TUSHARE_TOKEN=""',
        "# TUSHARE_TOKEN=''",
        '# TUSHARE_TOKEN=""',
        "# TICKFLOW_API_KEY=synthetic-sample-secret",
        "TICKFLOW_API_KEY=synthetic-sample-secret",
        # 纯文档行（无赋值 =）不构成违规。
        "# TUSHARE_TOKEN 从 tushare.pro 获取",
        # 双层注释只识别一层，仍按注释不激活处理。
        "##TUSHARE_TOKEN=synthetic-placeholder",
    )
    for text in allowed:
        assert _env_example_sensitive_violations(text) == [], f"guard false-positive: {text!r}"


def test_env_example_carries_no_real_style_tushare_credential() -> None:
    """Issue #178 协调侧安全收敛：.env.example 随 Electron resources 分发并首启复制进
    用户 .env（Dockerfile 不复制它），TUSHARE_TOKEN 的一切赋值形态——激活、注释、
    export、引号键、重复记录——都必须空值。断言只接收已计算的变量名列表，不输出值。"""
    text = _read_text(REPO_ROOT / ".env.example")
    violations = _env_example_sensitive_violations(text)
    assert violations == [], "TUSHARE_TOKEN assignments in .env.example (active, commented, exported or duplicated) must be commented out or empty"


def test_ci_windows_build_job_covers_packaged_templates() -> None:
    """Issue #178：CI 的 Windows 候选构建作业存在、跑打包与模板校验，且不发 tag / 不发布。"""
    import yaml

    doc = yaml.safe_load((REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text("utf-8"))
    jobs = doc["jobs"]
    assert "desktop-windows-build" in jobs
    job = jobs["desktop-windows-build"]
    assert job["runs-on"] == "windows-latest"
    # 手动触发默认不跑重量级 Windows 构建，仅显式 desktop_artifacts=true 时执行。
    assert job["if"] == (
        "github.event_name == 'workflow_dispatch' && inputs.desktop_artifacts == true"
        " || github.event_name == 'pull_request' && needs.changes.outputs.desktop == 'true'"
    )
    assert doc[True]["workflow_dispatch"]["inputs"]["desktop_artifacts"]["default"] is False
    assert job["permissions"] == {"contents": "read"}
    steps = {step["name"]: step for step in job["steps"]}
    assert "Build desktop candidate (publish never)" in steps
    assert "Verify packaged desktop template resources" in steps
    assert "Desktop node tests" in steps
    assert "Verify updater artifacts" in steps
    # 证据不能只看 job 绿灯：updater 校验对空 dist 跳过，成品存在性必须前置确认。
    step_order = [step["name"] for step in job["steps"]]
    assert step_order.index("Verify packaged desktop template resources") < step_order.index("Verify updater artifacts")
    # PR checkout 显式取 PR head SHA；手动触发取 github.sha（候选分支运行时人工校对实际 SHA）。
    checkout_with = steps["Checkout"]["with"]
    assert checkout_with["persist-credentials"] is False
    assert checkout_with["ref"] == "${{ github.event.pull_request.head.sha || github.sha }}"
    assert steps["Build desktop candidate (publish never)"]["env"]["DSA_SKIP_DEVMODE_CHECK"] == "true"
    assert doc["jobs"]["changes"]["outputs"]["desktop"] == "${{ steps.filter.outputs.desktop }}"


def test_backend_scripts_read_shared_hidden_import_list() -> None:
    ps_script = _read_text(REPO_ROOT / "scripts" / "build-backend.ps1")
    sh_script = _read_text(REPO_ROOT / "scripts" / "build-backend-macos.sh")

    assert SHARED_HIDDEN_IMPORTS_FILE in ps_script
    assert SHARED_HIDDEN_IMPORTS_FILE in sh_script
    assert "$PSScriptRoot" in ps_script
    assert "${SCRIPT_DIR}" in sh_script

    assert 'hidden_imports=(\n' not in sh_script
    assert "'multipart.multipart'," not in ps_script

    assert '"--hidden-import=$_"' in ps_script
    assert '"--hidden-import=${module}"' in sh_script

    assert "hidden imports list not found" in ps_script
    assert "hidden imports list is empty" in ps_script
    assert "hidden imports list not found" in sh_script
    assert "hidden imports list is empty" in sh_script

    # Literal-path reads: checkout paths with '[', ']' or spaces must not be treated as wildcards.
    assert "Test-Path -LiteralPath $hiddenImportsFile -PathType Leaf" in ps_script
    assert "Get-Content -LiteralPath $hiddenImportsFile" in ps_script


def test_windows_build_pipelines_stage_desktop_db_guard_helper() -> None:
    """Issue #179: NSIS 预安装备份 helper 必须由构建管线产出并进入打包资源。"""
    backend_script = _read_text(REPO_ROOT / "scripts" / "build-backend.ps1")
    desktop_script = _read_text(REPO_ROOT / "scripts" / "build-desktop.ps1")
    installer_nsh = _read_text(REPO_ROOT / "apps" / "dsa-desktop" / "installer.nsh")
    entry_py = _read_text(REPO_ROOT / "scripts" / "desktop_db_guard_entry.py")

    # backend 构建产出 onefile helper（同一 desktop_db_guard 实现）。
    assert "'desktop_db_guard'" in backend_script
    assert "--onefile" in backend_script
    assert "desktop_db_guard_entry.py" in backend_script
    assert "dist\\desktop_db_guard.exe" in backend_script

    # desktop 构建把 helper 放进 electron-builder build resources。
    assert "desktop_db_guard.exe" in desktop_script
    assert "apps\\dsa-desktop\\build" in desktop_script
    assert "Run scripts\\build-backend.ps1 first" in desktop_script

    # NSIS 在卸载前用 helper 做逻辑快照；卸载器路径不重复备份。
    assert "desktop_db_guard.exe" in installer_nsh
    assert "--desktop-db-snapshot" in installer_nsh
    assert "nsis-preinstall" in installer_nsh
    assert "${APP_PACKAGE_NAME}" in installer_nsh
    assert "BUILD_UNINSTALLER" in installer_nsh
    assert "_CHECK_APP_RUNNING" in installer_nsh

    # helper 入口只做分发，快照语义来自共享模块。
    assert "run_desktop_db_snapshot_cli" in entry_py
    assert "run_desktop_db_identity_check_cli" in entry_py
