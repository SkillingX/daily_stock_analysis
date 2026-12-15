"""Security regressions for fork PR review workflow event/permission boundaries.
Run: python -m pytest tests/test_pr_review_workflow.py
Reads actual workflow configuration; GitHub execution still needs remote acceptance.
"""
from pathlib import Path
import importlib.util
import json
import yaml

REPO = 'owner/repo'
REVIEWED_SHA = 'sha-reviewed'
BASE_REF = 'main'
CI_SECTION_UNKNOWN = '❓ 未知'
CI_ENV_NAMES = ('CI_CHECK_EVIDENCE', 'CI_HAS_PY_CHANGES', 'GITHUB_REPOSITORY', 'GITHUB_HEAD_SHA', 'GITHUB_BASE_REF')


def test_privileged_pr_metadata_jobs_do_not_checkout_or_execute_pr_code():
    workflow = yaml.load(Path('.github/workflows/pr-review.yml').read_text(), Loader=yaml.BaseLoader)
    for job in workflow['jobs'].values():
        if "github.event_name == 'pull_request_target'" in job.get('if', ''):
            for step in job['steps']:
                if 'actions/checkout' in step.get('uses', ''):
                    assert step['with']['ref'] == '${{ github.event.pull_request.base.sha }}'
            if job.get('permissions', {}).get('issues') == 'write':
                assert all('actions/checkout' not in step.get('uses', '') for step in job['steps'])
                assert all('run' not in step for step in job['steps'])
            else:
                assert 'head.repo.full_name == github.repository' in job['if']
                assert job.get('permissions', {}).get('contents') == 'read'
        elif any('actions/checkout' in step.get('uses', '') for step in job['steps']):
            assert "github.event_name != 'pull_request_target'" in job.get('if', '')
            assert job.get('permissions', {}).get('contents') == 'read'
            assert 'write' not in job.get('permissions', {}).values()
    assert 'pull_request' in workflow['on']
    assert 'pull_request_target' in workflow['on']
    assert 'allow-unsafe-pr-checkout' not in Path('.github/workflows/pr-review.yml').read_text()


def test_metadata_handler_ignores_stale_events_and_treats_filenames_as_data():
    import json
    import subprocess
    import shutil
    import pytest
    node = shutil.which('node')
    if not node:
        pytest.skip('Node is needed to execute the actual github-script handler')
    workflow = yaml.load(Path('.github/workflows/pr-review.yml').read_text(), Loader=yaml.BaseLoader)
    script = workflow['jobs']['metadata']['steps'][0]['with']['script']
    for current, expected_writes in [('new-sha', 0), ('expected-sha', 2)]:
        harness = '''
        const writes = [];
        const context = {repo: {owner:'fixture',repo:'fixture'},issue:{number:1}};
        process.env.EXPECTED_HEAD_SHA='expected-sha';
        const github={rest:{pulls:{get:async()=>({data:{head:{sha:CURRENT}}}),listFiles:'files'},issues:{listLabelsForRepo:'labels',listComments:'comments',addLabels:async(args)=>writes.push(args),createComment:async(args)=>writes.push(args),updateComment:async(args)=>writes.push(args)}}};
        github.paginate=async(method)=>method==='files'?[{filename:'data_provider/$(touch SHOULD_NOT_EXIST).py'}]:method==='labels'?[{name:'data-source'}]:[];
        (async()=>{SCRIPT})().then(()=>process.stdout.write(JSON.stringify(writes)));
        '''.replace('CURRENT', json.dumps(current)).replace('SCRIPT', script)
        result = json.loads(subprocess.check_output([node, '-e', harness], text=True))
        assert len(result) == expected_writes
        if result:
            assert result[0]['labels'] == ['data-source']
            assert '未执行，不代表通过' in result[1]['body']
            assert '$(touch' not in result[1]['body']



def _load_ai_review_module():
    script = Path('.github/scripts/ai_review.py').resolve()
    spec = importlib.util.spec_from_file_location('ai_review_under_test', script)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _job(conclusion='success', workflow='PR Review', event='pull_request', job='auto-check', **extra):
    entry = {'workflow': workflow, 'event': event, 'job': job, 'conclusion': conclusion}
    entry.update(extra)
    return entry


def _snapshot(static=None, main_backend=None, repository=REPO, head_sha=REVIEWED_SHA, base_ref=BASE_REF):
    snapshot = {'repository': repository, 'head_sha': head_sha, 'base_ref': base_ref}
    if static is not None:
        snapshot['static'] = static
    if main_backend is not None:
        snapshot['main_backend'] = main_backend
    return snapshot


def _build_prompt(monkeypatch, evidence=None, base_ref=BASE_REF):
    """Build the full review prompt via the normal entry point with fixture env."""
    module = _load_ai_review_module()
    for name in CI_ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv('GITHUB_REPOSITORY', REPO)
    monkeypatch.setenv('GITHUB_HEAD_SHA', REVIEWED_SHA)
    monkeypatch.setenv('GITHUB_BASE_REF', base_ref)
    if evidence is not None:
        monkeypatch.setenv('CI_CHECK_EVIDENCE', evidence if isinstance(evidence, str) else json.dumps(evidence))
    return module.build_prompt('+ diff line', ['src/x.py'], False, 'title', 'body')


def _ci_section(prompt):
    start = prompt.index('## CI 检查状态')
    end = prompt.index('## 必须对齐的审查规则')
    return prompt[start:end]


def _line_with(section, text):
    return next(line for line in section.splitlines() if text in line)


def _assert_all_unknown(section):
    for name in ('PR 静态检查', '主 CI 后端门禁', 'Python 语法检查', 'Flake8'):
        assert CI_SECTION_UNKNOWN in _line_with(section, name)


def test_pr_review_workflow_does_not_inject_ci_evidence():
    # Trusted workflow passes no CI status inputs; runtime prompt must therefore
    # render every check as unknown instead of inferring outcomes.
    assert 'CI_CHECK_EVIDENCE' not in Path('.github/workflows/pr-review.yml').read_text()


def test_prompt_without_evidence_env_shows_all_checks_unknown(monkeypatch):
    for name in CI_ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    module = _load_ai_review_module()
    prompt = module.build_prompt('+ diff line', ['src/x.py'], False, 'title', 'body')
    _assert_all_unknown(_ci_section(prompt))
    assert '不得假设' in prompt
    # Stale coverage claims must be gone from the whole prompt.
    assert '未包含在 CI' not in prompt
    assert '不在 CI 覆盖范围' not in prompt


def test_prompt_reports_matching_snapshot_with_actual_coverage(monkeypatch):
    evidence = _snapshot(
        static=_job(steps={'python-syntax': 'success', 'flake8': 'success'}),
        main_backend=_job(workflow='CI', job='backend-gate'),
    )
    section = _ci_section(_build_prompt(monkeypatch, evidence=evidence))
    assert '✅ 通过' in _line_with(section, 'PR 静态检查')
    assert '✅ 通过' in _line_with(section, '主 CI 后端门禁')
    assert '✅ 通过' in _line_with(section, 'Python 语法检查')
    assert '✅ 通过' in _line_with(section, 'Flake8')
    # Coverage described per current workflow definitions, ci_gate.sh included in main CI.
    assert 'backend-gate-deterministic' in section
    assert 'ci_gate.sh' in section
    assert 'backend-tests-shard' in section
    assert 'ai-governance' in section


def test_prompt_rejects_wrong_workflow_trigger_or_job(monkeypatch):
    evidence = _snapshot(
        static=_job(workflow='CI'),
        main_backend=_job(workflow='PR Review', job='backend-gate'),
    )
    _assert_all_unknown(_ci_section(_build_prompt(monkeypatch, evidence=evidence)))

    evidence = _snapshot(
        static=_job(event='pull_request_target'),
        main_backend=_job(workflow='CI', job='backend-gate', event='push'),
    )
    _assert_all_unknown(_ci_section(_build_prompt(monkeypatch, evidence=evidence)))

    evidence = _snapshot(static=_job(job='unrelated-job'))
    _assert_all_unknown(_ci_section(_build_prompt(monkeypatch, evidence=evidence)))


def test_prompt_rejects_other_sha_repo_or_base(monkeypatch):
    for snapshot in (
        _snapshot(head_sha='sha-other', static=_job()),
        _snapshot(repository='other/repo', static=_job()),
        _snapshot(base_ref='dev', static=_job()),
        _snapshot(base_ref=f'refs/heads/{BASE_REF}', static=_job()),  # ref form is fine only for the same branch
    ):
        if snapshot['base_ref'] == f'refs/heads/{BASE_REF}':
            section = _ci_section(_build_prompt(monkeypatch, evidence=snapshot))
            assert '✅ 通过' in _line_with(section, 'PR 静态检查')
        else:
            _assert_all_unknown(_ci_section(_build_prompt(monkeypatch, evidence=snapshot)))


def test_prompt_treats_malformed_evidence_as_unknown(monkeypatch):
    for bad in ('not json', '[]', '{"repository": 1}', json.dumps(_snapshot(static=_job(conclusion=['ok'])))):
        section = _ci_section(_build_prompt(monkeypatch, evidence=bad))
        _assert_all_unknown(section)


def test_static_failure_keeps_components_unknown_and_is_not_auto_blocker(monkeypatch):
    evidence = _snapshot(static=_job(conclusion='failure'))
    prompt = _build_prompt(monkeypatch, evidence=evidence)
    section = _ci_section(prompt)
    assert '❌ 失败' in _line_with(section, 'PR 静态检查')
    assert CI_SECTION_UNKNOWN in _line_with(section, 'Python 语法检查')
    assert CI_SECTION_UNKNOWN in _line_with(section, 'Flake8')
    # Only a failed main backend gate is an automatic CI merge blocker.
    blocking = prompt[prompt.index('## 阻断 vs 建议的判定标准'):prompt.index('以下问题仅放入建议项')]
    assert 'backend-gate' in blocking
    assert '唯一自动阻断' in blocking


def test_backend_gate_failure_is_distinguished_from_missing_evidence(monkeypatch):
    evidence = _snapshot(main_backend=_job(workflow='CI', job='backend-gate', conclusion='failure'))
    prompt = _build_prompt(monkeypatch, evidence=evidence)
    section = _ci_section(prompt)
    assert '❌ 失败' in _line_with(section, '主 CI 后端门禁')
    assert CI_SECTION_UNKNOWN in _line_with(section, 'PR 静态检查')
    assert '主 CI 后端门禁' in prompt[prompt.index('## 阻断 vs 建议的判定标准'):]


def test_no_python_flag_only_counts_on_matched_static_job(monkeypatch):
    evidence = _snapshot(static=_job(no_python_changes=True))
    section = _ci_section(_build_prompt(monkeypatch, evidence=evidence))
    assert '⏭️ 跳过' in _line_with(section, 'Python 语法检查')
    assert '⏭️ 跳过' in _line_with(section, 'Flake8')

    # The same flag on an unmatched static job must not leak a skip hint.
    evidence = _snapshot(static=_job(workflow='CI', no_python_changes=True))
    section = _ci_section(_build_prompt(monkeypatch, evidence=evidence))
    assert CI_SECTION_UNKNOWN in _line_with(section, 'Python 语法检查')
    assert CI_SECTION_UNKNOWN in _line_with(section, 'Flake8')


def test_explicit_step_statuses_beat_inference_and_partial_stays_unknown(monkeypatch):
    evidence = _snapshot(static=_job(steps={'flake8': 'failure'}))
    section = _ci_section(_build_prompt(monkeypatch, evidence=evidence))
    assert '❌ 失败' in _line_with(section, 'Flake8')
    assert CI_SECTION_UNKNOWN in _line_with(section, 'Python 语法检查')

    # A successfully matched static job that knows there are no Python changes
    # makes both components skipped, even over stale step statuses.
    evidence = _snapshot(static=_job(no_python_changes=True, steps={'python-syntax': 'success', 'flake8': 'pending'}))
    section = _ci_section(_build_prompt(monkeypatch, evidence=evidence))
    assert '⏭️ 跳过' in _line_with(section, 'Python 语法检查')
    assert '⏭️ 跳过' in _line_with(section, 'Flake8')


def test_dev_base_pr_cannot_inherit_main_backend_gate(monkeypatch):
    # CI pull_request jobs activate only for the main base, so a backend-gate
    # row matching a dev-based runtime environment cannot speak for this PR;
    # PR Review static evidence for the same dev PR remains acceptable.
    evidence = _snapshot(
        static=_job(),
        main_backend=_job(workflow='CI', job='backend-gate'),
        base_ref='dev',
    )
    section = _ci_section(_build_prompt(monkeypatch, evidence=evidence, base_ref='dev'))
    assert '✅ 通过' in _line_with(section, 'PR 静态检查')
    assert CI_SECTION_UNKNOWN in _line_with(section, '主 CI 后端门禁')

    # A main-based PR still accepts the matched backend-gate row.
    evidence = _snapshot(
        static=_job(),
        main_backend=_job(workflow='CI', job='backend-gate'),
    )
    section = _ci_section(_build_prompt(monkeypatch, evidence=evidence))
    assert '✅ 通过' in _line_with(section, '主 CI 后端门禁')


def test_blocking_rule_keeps_other_required_ci_gates(monkeypatch):
    prompt = _build_prompt(monkeypatch, evidence={})
    blocking = prompt[prompt.index('## 阻断 vs 建议的判定标准'):prompt.index('以下问题仅放入建议项')]
    # The rule scopes backend-gate to the checks described here and must not
    # imply it is the only blocking CI check in the repository.
    assert '唯一自动阻断项' in blocking
    assert '其他必需 CI 门禁' in blocking


def test_backend_gate_classification_is_single_sourced_across_prompt(monkeypatch):
    prompt = _build_prompt(monkeypatch, evidence={})
    rules = prompt[prompt.index('## 必须对齐的审查规则'):prompt.index('## 阻断 vs 建议的判定标准')]
    suggestions = prompt[prompt.index('以下问题仅放入建议项'):]
    # Rule 4 defers to the authoritative classification instead of restating it.
    assert '未显示通过' not in rules
    # Suggestion scope: missing/pending/skipped evidence without documented
    # verification; a verified pass needs no duplicate local evidence; a
    # confirmed failure is handled by the blocking section, not here.
    suggestion_line = _line_with(suggestions, '主 CI 后端门禁')
    for status in ('❓ 未知', '⏳ 未完成', '⏭️ 跳过'):
        assert status in suggestion_line
    assert '✅ 通过' in suggestion_line
    assert '❌ 失败' in suggestion_line and '阻断' in suggestion_line


def test_review_rules_use_same_evidence_wording_as_ci_section(monkeypatch):
    prompt = _build_prompt(monkeypatch, evidence={})
    rules = prompt[prompt.index('## 必须对齐的审查规则'):]
    assert 'CI 检查状态' in rules
    assert '未知' in rules
    assert '不得假设' in rules
    # Rule 4 must not carry the stale claim that ci_gate.sh is absent from CI.
    assert 'ci_gate.sh' not in rules or '未包含' not in rules
