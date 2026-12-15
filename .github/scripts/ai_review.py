#!/usr/bin/env python3
"""
AI code review script used by GitHub Actions PR Review workflow.
"""
import json
import os
import re
import subprocess
from typing import Any


MAX_DIFF_LENGTH = 18000
REVIEW_PATHS = [
    '*.py',
    '*.md',
    'README.md',
    'AGENTS.md',
    'docs/**',
    '.github/PULL_REQUEST_TEMPLATE.md',
    'requirements.txt',
    '.github/requirements-ci.txt',
    'pyproject.toml',
    'setup.cfg',
    '.github/workflows/*.yml',
    '.github/scripts/*.py',
    'apps/dsa-web/**',
]


def run_git(args):
    result = subprocess.run(args, capture_output=True, text=True)
    if result.returncode != 0:
        print(f"⚠️ git command failed: {' '.join(args)}")
        print(result.stderr.strip())
        return ''
    return result.stdout.strip()


def _event_payload() -> dict[str, Any]:
    """Load the trusted GitHub event payload the runner provides, if any."""
    event_path = os.environ.get('GITHUB_EVENT_PATH')
    if not event_path:
        return {}
    try:
        with open(event_path, 'r', encoding='utf-8') as f:
            payload = json.load(f)
    except (OSError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _trusted_base_sha(payload: dict[str, Any]) -> str:
    """Extract the PR base commit SHA from a trusted event payload.

    Only a canonical full commit SHA (40 lowercase hex chars) is accepted, so
    a malformed event string can never resolve as a moving revision.
    """
    pr = payload.get('pull_request')
    base = pr.get('base') if isinstance(pr, dict) else None
    sha = base.get('sha') if isinstance(base, dict) else None
    if isinstance(sha, str) and re.fullmatch(r'[0-9a-f]{40}', sha):
        return sha
    return ''


def _merge_range() -> str:
    """Review range pinned to the trusted event base SHA on the PR path.

    Falls back to the live base branch ref only when no trusted event base is
    available (manual/local historical entry), mirroring the workflow which
    checks out the exact base commit.
    """
    head = os.environ.get('GITHUB_HEAD_SHA', 'HEAD')
    base_sha = _trusted_base_sha(_event_payload())
    if base_sha:
        return f'{base_sha}...{head}'
    return f'origin/{os.environ.get("GITHUB_BASE_REF", "main")}...{head}'


def get_diff() -> tuple[str, bool]:
    """Get PR diff content for review-relevant files."""
    diff = run_git(['git', 'diff', _merge_range(), '--', *REVIEW_PATHS])
    truncated = len(diff) > MAX_DIFF_LENGTH
    return diff[:MAX_DIFF_LENGTH], truncated


def get_changed_files() -> list[str]:
    """Get changed file list for review-relevant files."""
    output = run_git(['git', 'diff', '--name-only', _merge_range(), '--', *REVIEW_PATHS])
    return output.split('\n') if output else []


def get_pr_context() -> tuple[str, str]:
    """Read PR title/body from GitHub event payload when available."""
    pr = _event_payload().get('pull_request')
    if not isinstance(pr, dict):
        return '', ''

    def text(value: Any) -> str:
        return value.strip() if isinstance(value, str) else ''

    return text(pr.get('title')), text(pr.get('body'))


def classify_files(files):
    py_files = [f for f in files if f.endswith('.py')]
    doc_files = [f for f in files if f.endswith('.md') or f.startswith('docs/') or f in ('README.md', 'AGENTS.md')]
    frontend_files = [f for f in files if f.startswith('apps/dsa-web/') or f.endswith(('.tsx', '.ts'))]
    ci_files = [f for f in files if f.startswith('.github/workflows/')]
    config_files = [
        f for f in files if f in ('requirements.txt', '.github/requirements-ci.txt', 'pyproject.toml', 'setup.cfg', '.github/PULL_REQUEST_TEMPLATE.md')
    ]
    return py_files, doc_files, frontend_files, ci_files, config_files


CI_STATUS_LABELS = {
    'success': '✅ 通过',
    'failure': '❌ 失败',
    'pending': '⏳ 未完成',
    'skipped': '⏭️ 跳过',
}
CI_STATUS_UNKNOWN = '❓ 未知'
# The only check identities the prompt may report, matching the current
# workflow definitions: PR Review runs auto-check for PRs via the
# pull_request event (workflow_dispatch also exists but yields no PR
# evidence), and CI runs backend-gate on pull_request.
CI_STATIC_JOB = ('PR Review', 'pull_request', 'auto-check')
CI_MAIN_BACKEND_JOB = ('CI', 'pull_request', 'backend-gate')


def _matched_job(snapshot: dict[str, Any], key: str, identity: tuple[str, str, str]) -> dict[str, Any] | None:
    """Return the snapshot's job entry only if it matches the exact identity."""
    job = snapshot.get(key)
    if not isinstance(job, dict):
        return None
    if (job.get('workflow'), job.get('event'), job.get('job')) != identity:
        return None
    conclusion = job.get('conclusion')
    if not isinstance(conclusion, str) or conclusion not in CI_STATUS_LABELS:
        return None
    return job


def _load_ci_snapshot() -> dict[str, Any]:
    """Load the optional CI evidence snapshot from CI_CHECK_EVIDENCE.

    The snapshot is only trusted when its repository, head SHA, base ref and
    the exact base commit SHA all match the trusted runner environment (the
    event payload's pull_request.base.sha). Without a verifiable trusted base
    SHA, or on any mismatch, malformed shape or missing input, an empty dict
    is returned so every check renders as unknown.
    """
    raw = os.environ.get('CI_CHECK_EVIDENCE', '')
    repo = os.environ.get('GITHUB_REPOSITORY', '')
    head_sha = os.environ.get('GITHUB_HEAD_SHA', '')
    base_ref = os.environ.get('GITHUB_BASE_REF', '')
    base_sha = _trusted_base_sha(_event_payload())
    if not raw or not repo or not head_sha or not base_ref or not base_sha:
        return {}
    try:
        snapshot = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    if not isinstance(snapshot, dict):
        return {}
    base = snapshot.get('base_ref')
    base = base.removeprefix('refs/heads/') if isinstance(base, str) else None
    if (snapshot.get('repository'), snapshot.get('head_sha'), base, snapshot.get('base_sha')) != (repo, head_sha, base_ref, base_sha):
        return {}
    return snapshot


def _build_ci_context() -> str:
    """Build CI evidence section from the optional trusted snapshot."""
    snapshot = _load_ci_snapshot()
    static = _matched_job(snapshot, 'static', CI_STATIC_JOB)
    # CI pull_request jobs only activate for the main base, so a backend-gate
    # row can never speak for a PR targeting another branch (e.g. dev).
    main_backend = (
        _matched_job(snapshot, 'main_backend', CI_MAIN_BACKEND_JOB)
        if os.environ.get('GITHUB_BASE_REF', '') == 'main'
        else None
    )

    def label(job: dict[str, Any] | None) -> str:
        return CI_STATUS_LABELS[job['conclusion']] if job else CI_STATUS_UNKNOWN

    # Step statuses and the no-Python flag only count when attached to the
    # matched static job; detached values are never inferred from elsewhere.
    steps = static.get('steps') if static else None
    steps = steps if isinstance(steps, dict) else {}

    def component_label(name: str) -> str:
        if static is None:
            return CI_STATUS_UNKNOWN
        overall = static['conclusion']
        # A conclusively skipped job never ran either component, and a
        # successfully matched job that knows there are no Python changes
        # outranks any stale step statuses attached to it.
        if overall == 'skipped' or (overall == 'success' and static.get('no_python_changes') is True):
            return CI_STATUS_LABELS['skipped']
        status = steps.get(name)
        if not isinstance(status, str) or status not in CI_STATUS_LABELS:
            return CI_STATUS_UNKNOWN
        # Terminal jobs cannot carry pending step evidence, and an overall
        # success contradicts a failed or still-pending component; keep the
        # overall result and mark the conflicting component unknown instead
        # of surfacing impossible values.
        if overall != 'pending' and status == 'pending':
            return CI_STATUS_UNKNOWN
        if overall == 'success' and status == 'failure':
            return CI_STATUS_UNKNOWN
        return CI_STATUS_LABELS[status]

    lines = ["\n## CI 检查状态（按当前证据汇总）"]
    if static or main_backend:
        lines.append("> 仅显示能对应\"当前受检提交 + 对应检查任务\"的证据；显示未知的项目不代表通过或失败。")
    else:
        lines.append("> ⚠️ 当前未获得任何能对应本次受检提交的 CI 证据。以下各项均为未知，审查时不得假设任何 CI 已通过，验证相关判断应标注为\"无法确认\"。")
    lines.append(f"- PR 静态检查 (PR Review / auto-check，仅覆盖本 PR 变更 Python 文件的 py_compile 与 flake8 E9/F63/F7/F82): **{label(static)}**")
    lines.append(f"- 主 CI 后端门禁 (CI / backend-gate：聚合 ai-governance、backend-gate-deterministic（执行 `./scripts/ci_gate.sh syntax/flake8/deterministic`）及 4 个离线 pytest 分片 backend-tests-shard): **{label(main_backend)}**")
    lines.append(f"- Python 语法检查 (py_compile): **{component_label('python-syntax')}**")
    lines.append(f"- Flake8 严重错误检查 (E9/F63/F7/F82): **{component_label('flake8')}**")
    lines.append("")
    lines.append("> 判读规则：静态检查通过只确认其自身覆盖范围，不等价于主 CI 后端门禁通过；主 CI 后端门禁按上句描述的实际覆盖理解。总体失败而缺少分项证据时，保留总体失败并把分项标为未知，不得推断 Flake8 或语法检查通过。\"⏳ 未完成\"表示检查尚在运行，\"⏭️ 跳过\"表示该检查明确未执行，两者与未知不同。本段所述检查中，只有主 CI 后端门禁显示\"❌ 失败\"构成自动 CI 合入阻断；仓库其他必需 CI 门禁照常按各自规则适用，本段不替代它们。静态检查失败属辅助证据，按其覆盖范围处理，除非构成具体正确性缺陷。")
    lines.append("")
    return '\n'.join(lines)


def build_prompt(diff_content: str, files: list[str], truncated: bool, pr_title: str, pr_body: str) -> str:
    """Build AI review prompt aligned with AGENTS.md requirements."""
    truncate_notice = ''
    if truncated:
        truncate_notice = "\n\n> ⚠️ 注意：diff 过长已截断，请基于可见内容审查并标注不确定点。\n"

    py_files, doc_files, frontend_files, ci_files, config_files = classify_files(files)
    ci_context = _build_ci_context()
    return f"""你是本仓库的 PR 审查助手。请根据变更内容和 PR 描述，执行“代码 + 文档 + CI”联合审查。

## PR 信息
- 标题: {pr_title or '(empty)'}
- 描述:
{pr_body or '(empty)'}

## 修改文件统计
- Python: {len(py_files)}
- Docs/Markdown: {len(doc_files)}
- Frontend (apps/dsa-web): {len(frontend_files)}
- CI Workflow: {len(ci_files)}
- Config/Template: {len(config_files)}

修改文件列表:
{', '.join(files)}{truncate_notice}

## 代码变更 (diff)
```diff
{diff_content}
```
{ci_context}
## 必须对齐的审查规则（来自仓库 AGENTS.md）
1. 必要性（Necessity）：是否有明确问题/业务价值，避免无效重构。
2. 关联性（Traceability）：是否有关联 Issue（Fixes/Refs）；自然语言关联（如"关联 issue 为 #xxx"）也可接受，不因格式问题判定不通过。无 Issue 时是否给出动机与验收标准。
3. 类型判定（Type）：fix/feat/refactor/docs/chore/test 是否匹配。
4. 描述完整性（Description Completeness）：是否包含背景、范围、验证命令与结果、兼容性风险、回滚方案。判断验证是否充分时，必须与上方"CI 检查状态"段落使用相同口径：（a）仅当某检查对当前受检提交显示"✅ 通过"时才可认定该检查通过，PR 描述可引用该结果而不必重复贴对应本地输出；（b）显示"❓ 未知"或"⏳ 未完成"的检查不得假设其已通过，验证充分性应标注为"无法确认"；（c）静态检查通过仅确认其自身覆盖范围，不等价于主 CI 后端门禁（backend-gate，含 `./scripts/ci_gate.sh` 的 syntax/flake8/deterministic 与离线测试分片）通过；（d）对 Python 后端改动，验证证据的充分性按下方"阻断 vs 建议的判定标准"中对主 CI 后端门禁的统一分类执行。
5. 合入判定（Merge Readiness）：给出 Ready / Not Ready，并列出阻断项。
6. 若涉及用户可见能力，检查 README.md 与 docs/CHANGELOG.md 是否同步。

## 阻断 vs 建议的判定标准
仅以下问题可判定为 Not Ready（阻断项/必改项）：
- 代码存在正确性或安全性问题（逻辑错误、异常吞没、安全漏洞等）
- 主 CI 后端门禁（backend-gate）在上方"CI 检查状态"中显示"❌ 失败"（本提示所述检查中唯一自动阻断项，仓库其他必需 CI 门禁照常按各自规则适用；PR Review 静态检查失败属辅助证据，按其覆盖范围列入建议项，除非构成具体正确性缺陷）
- PR 描述与实际改动内容存在实质性矛盾
- 缺少回滚方案

以下问题仅放入建议项，不影响合入判定：
- issue 关联格式不规范
- Python 后端改动中主 CI 后端门禁的证据缺口：显示"❓ 未知"、"⏳ 未完成"或"⏭️ 跳过"且 PR 描述未说明补充的本地或其他验证时，建议补充验证证据；显示"✅ 通过"时无需重复本地证据；显示"❌ 失败"时不属建议项，按上方阻断项处理
- 描述中非关键性措辞或格式问题
- 注释语言风格、无关锁文件变更等

## 审查输出要求
- 使用中文。
- 先给"结论"：`Ready to Merge` 或 `Not Ready`。
- 再给结构化结果：
  - 必要性：通过/不通过 + 理由
  - 关联性：通过/不通过 + 证据
  - 类型：建议类型
  - 描述完整性：完整/不完整（缺失项）
  - 风险级别：低/中/高 + 关键风险
  - 必改项（最多 5 条，仅限阻断条件，按优先级）
  - 建议项（最多 5 条）
- 必改项仅包含上述阻断条件中的问题；格式、关联、验证证据等非阻断问题放入建议项。
- 对发现的问题，尽量定位到文件路径并说明影响。
- 如果信息不足，明确写“基于当前 diff/PR 描述无法确认”。
"""


def review_with_gemini(prompt):
    """Run review with Gemini API."""
    api_key = os.environ.get('GEMINI_API_KEY')
    model = os.environ.get('GEMINI_MODEL') or os.environ.get('GEMINI_MODEL_FALLBACK') or 'gemini-2.5-flash'

    if not api_key:
        print("❌ Gemini API Key 未配置（检查 GitHub Secrets: GEMINI_API_KEY）")
        return None

    print(f"🤖 使用模型: {model}")

    try:
        from google import genai
        client = genai.Client(api_key=api_key)
        response = client.models.generate_content(
            model=model,
            contents=prompt
        )
        print(f"✅ Gemini ({model}) 审查成功")
        return response.text
    except ImportError as e:
        print(f"❌ Gemini 依赖未安装: {e}")
        print("   请确保安装了 google-genai: pip install google-genai")
        return None
    except Exception as e:
        print(f"❌ Gemini 审查失败: {type(e).__name__}")
        return None


def review_with_openai(prompt):
    """Run review with OpenAI-compatible API as fallback."""
    api_key = os.environ.get('OPENAI_API_KEY')
    base_url = os.environ.get('OPENAI_BASE_URL') or 'https://api.openai.com/v1'
    model = os.environ.get('OPENAI_MODEL') or 'gpt-4o-mini'

    if not api_key:
        print("❌ OpenAI API Key 未配置（检查 GitHub Secrets: OPENAI_API_KEY）")
        return None

    print(f"🌐 Base URL: {base_url}")
    print(f"🤖 使用模型: {model}")

    try:
        from openai import OpenAI
        client = OpenAI(api_key=api_key, base_url=base_url)
        response = client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": prompt}],
            max_tokens=2000,
            temperature=0.3
        )
        print(f"✅ OpenAI 兼容接口 ({model}) 审查成功")
        return response.choices[0].message.content
    except ImportError as e:
        print(f"❌ OpenAI 依赖未安装: {e}")
        print("   请确保安装了 openai: pip install openai")
        return None
    except Exception as e:
        print(f"❌ OpenAI 兼容接口审查失败: {type(e).__name__}")
        return None


def ai_review(diff_content, files, truncated):
    """Run AI review: Gemini first, then OpenAI fallback."""
    pr_title, pr_body = get_pr_context()
    prompt = build_prompt(diff_content, files, truncated, pr_title, pr_body)

    result = review_with_gemini(prompt)
    if result:
        return result

    print("尝试使用 OpenAI 兼容接口...")
    result = review_with_openai(prompt)
    if result:
        return result

    return None


def main():
    diff, truncated = get_diff()
    files = get_changed_files()

    if not diff or not files:
        print("没有可审查的代码/文档/配置变更，跳过 AI 审查")
        summary_file = os.environ.get('GITHUB_STEP_SUMMARY')
        if summary_file:
            with open(summary_file, 'a', encoding='utf-8') as f:
                f.write("## 🤖 AI 代码审查\n\n✅ 没有可审查变更\n")
        return

    print(f"审查文件: {files}")
    if truncated:
        print(f"⚠️ Diff 内容已截断至 {MAX_DIFF_LENGTH} 字符")

    review = ai_review(diff, files, truncated)

    summary_file = os.environ.get('GITHUB_STEP_SUMMARY')

    strict_mode = os.environ.get('AI_REVIEW_STRICT', 'false').lower() == 'true'

    if review:
        if summary_file:
            with open(summary_file, 'a', encoding='utf-8') as f:
                f.write(f"## 🤖 AI 代码审查\n\n{review}\n")

        with open('ai_review_result.txt', 'w', encoding='utf-8') as f:
            f.write(review)

        print("AI 审查完成")
    else:
        print("⚠️ 所有 AI 接口都不可用")
        if summary_file:
            with open(summary_file, 'a', encoding='utf-8') as f:
                f.write("## 🤖 AI 代码审查\n\n⚠️ AI 接口不可用，请检查配置\n")
        if strict_mode:
            raise SystemExit("AI_REVIEW_STRICT=true and no AI review result is available")


if __name__ == '__main__':
    main()
