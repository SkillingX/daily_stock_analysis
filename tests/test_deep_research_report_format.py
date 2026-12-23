"""Replay structured research through parsers and both report templates.
Run: python -m pytest tests/test_deep_research_report_format.py
No live model or provider calls; records use the observed production payload shape.
"""
from typing import Any

import pytest
from src.deep_research.researchers.ownership import parse
from src.deep_research_dims.render import build_view, render_markdown, split_dim_sections
from tests.test_deep_research_dims import _all_default_dims


@pytest.mark.parametrize('template', ['deep_research_report_v2.j2', 'deep_research_dual_track.j2'])
@pytest.mark.parametrize('values', [{}, {'roe': 0.0, 'net_profit_yoy': -7.5}])
def test_financial_table_does_not_consume_following_prose(template, values):
    from src.deep_research_dims.fundamental_dim import build_fundamental_dim
    from tests.test_f1_financial_quality import context
    dims = _all_default_dims()
    dims['fundamental'] = build_fundamental_dim(context(values))
    markdown = render_markdown(build_view('样本', '300260', 'fixture', [], dims, []), template_name=template)
    assert '|\n盈利质量：' not in markdown
    rows = [line for line in markdown.splitlines() if line.startswith('| 归母净利同比 |')]
    if not values and template == 'deep_research_report_v2.j2':
        assert not rows
    else:
        assert rows and rows[-1] + '\n\n' in markdown


def test_saved_financial_table_boundary_is_repaired_without_changing_code_examples():
    from src.deep_research_dims.render import normalize_saved_markdown
    raw = '| 指标 | 值 |\n| --- | --- |\n| ROE | 尚未取得 |\n盈利质量：\n- 数据缺失\n'
    code = '\n```markdown\n' + raw + '```\n'
    normalized = normalize_saved_markdown(raw + code)
    assert '| ROE | 尚未取得 |\n\n盈利质量：' in normalized
    assert code in normalized
    assert normalize_saved_markdown(normalized) == normalized


@pytest.mark.parametrize('template', ['deep_research_report_v2.j2', 'deep_research_dual_track.j2'])
def test_ownership_objects_and_disclosure_sections_render_as_markdown(template):
    dims = _all_default_dims()
    dims['ownership'], _ = parse({'top_holders': [{'rank_or_note': '股东名单缺失', 'detail': '未取得原始公告', 'source': '未验证'}], 'executives': [{'name': '示例高管', 'source': 'announcement', 'detail': '公开职务'}]}, 0)
    markdown = render_markdown(build_view('样本', '300260', 'fixture', [], dims, []), template_name=template)
    assert '<details>' not in markdown and '<summary>' not in markdown
    assert 'source=None' not in markdown and "name='" not in markdown
    if template == 'deep_research_report_v2.j2':
        assert '示例高管' in markdown and '公开职务' in markdown and 'announcement' in markdown
        assert '股东名单缺失' in markdown and '未取得原始公告' in markdown


def test_legacy_markdown_is_normalized_without_changing_code():
    from src.deep_research_dims.render import normalize_saved_markdown
    raw = '<details>\n<summary>术语</summary>\n\n- name="{\'rank_or_note\': \'名单缺失\', \'detail\': \'未取得公告\', \'source\': \'未验证\'}" source=None\n\n</details>\n\n```html\n<details><summary>示例</summary></details>\n```\n'
    rendered = normalize_saved_markdown(raw)
    assert '- 名单缺失：未取得公告（来源：未验证）' in rendered
    assert 'source=None' not in rendered
    assert rendered.count('<details>') == 1  # code example only
    assert '```html\n<details><summary>示例</summary></details>\n```' in rendered
    assert normalize_saved_markdown(rendered) == rendered


@pytest.mark.parametrize('financial_table', [False, True])
def test_saved_report_detail_and_download_agree_without_rewriting_file(monkeypatch, tmp_path, financial_table):
    from types import SimpleNamespace
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from api.v1.endpoints import deep_research as endpoint
    from src.services import deep_research_service as service
    report_id = '300260_202610130930'
    path = tmp_path / (report_id + '.md')
    raw = '<!-- dim:ownership -->\n<details>\n<summary>历史报告</summary>\n\n- name=\'示例高管\' source=\'announcement\'\n\n</details>\n'
    if financial_table:
        raw = '| 指标 | 值 |\n| --- | --- |\n| ROE | 尚未取得 |\n盈利质量：\n- 数据缺失\n'
    path.write_text(raw)
    metadata = {'id': report_id, 'md_path': str(path), 'stock_code': '300260', 'stock_name': '样本'}
    record = SimpleNamespace(md_path=str(path), to_dict=lambda: metadata.copy())
    monkeypatch.setattr(service, 'get_db', lambda: SimpleNamespace(get_deep_research_report=lambda _: record))
    monkeypatch.setattr(endpoint, 'get_deep_research_dir', lambda: tmp_path)
    app = FastAPI()
    app.include_router(endpoint.router, prefix='/api/v1/deep-research')
    with TestClient(app) as client:
        detail = client.get(f'/api/v1/deep-research/reports/{report_id}')
        download = client.get(f'/api/v1/deep-research/reports/{report_id}/markdown')
    assert detail.status_code == download.status_code == 200
    assert detail.json()['data']['markdown'] == download.text
    assert '<details>' not in download.text and 'name=' not in download.text
    assert '<!-- dim:' not in download.text
    if financial_table:
        assert '| ROE | 尚未取得 |\n\n盈利质量：' in download.text
    else:
        assert '来源：announcement' in download.text
    assert 'filename*=' in download.headers['content-disposition']
    assert path.read_text() == raw


def test_partial_report_keeps_useful_content_before_limits_and_reference_in_its_subreport():
    from src.schemas.deep_research_dims import RetainedEvidence
    from src.deep_research_dims.render import split_dim_sections
    dims = _all_default_dims()
    dims['business'] = dims['business'].model_copy(update={
        'status': 'degraded', 'degraded_reason': '模型请求超时，未完成本维度研究',
        'narrative': '已取得主营产品收入。',
        'retained_evidence': [RetainedEvidence(tool='search', title='公司公告', url='https://example.com/report', source='公告', snippet='主营收入资料')],
    })
    # 情景研究未完成且无定性内容：合法非估值模式不成立，全局依据不足时才应
    # 出现规则作战计划表与 EV N/A（issue #64：不能用默认空壳冒充完整非估值报告）。
    dims['scenarios'] = dims['scenarios'].model_copy(update={
        'status': 'degraded', 'degraded_reason': '模型请求超时，未完成本维度研究',
    })
    dims['ownership'] = dims['ownership'].model_copy(update={'status': 'skipped'})
    md = render_markdown(build_view('样本', '300260', 'fixture', [], dims, []))
    assert '降级占位' not in md and '省钱模式' not in md
    assert '本次章节：' not in md and '未完整完成2项' not in md
    business = split_dim_sections(md)['business']
    assert business.index('已取得主营产品收入') < business.index('模型请求超时')
    assert '[公司公告](https://example.com/report)' in business
    assert '资料说明：模型请求超时' in business
    assert '规则作战计划' in md and 'EV：**N/A' not in md


def test_known_historical_scope_label_changes_without_inventing_failure_cause():
    from src.deep_research_dims.render import normalize_saved_markdown
    raw = '省钱模式：自选维度\n⚠️ 本维度生成不充分（未知旧错误），以下内容为降级占位。\n```\n省钱模式\n```\n'
    md = normalize_saved_markdown(raw)
    assert md.startswith('分析范围：自选维度')
    assert '未知旧错误' in md and '模型请求超时' not in md
    assert '降级占位' not in md and '```\n省钱模式\n```' in md


def test_shared_financial_template_explains_unknown_period_without_changing_eligibility():
    from src.services.fundamentals_service import _render_markdown
    from tests.test_f1_financial_quality import context
    from src.deep_research_dims.fundamental_dim import build_fundamental_dim
    dim = build_fundamental_dim(context({'roe': 4.56789})).model_dump(mode='json')
    field = dim['data_quality']['fields']['roe']
    field['quality'] = {'status': 'not_comparable', 'reason_codes': ['period_unknown', 'adjustment_mismatch', 'adjustment_unknown']}
    before = field.copy()
    md = _render_markdown('样本', '600519', 'fixture', {'financial': dim})
    assert '财期未知' in md and '调整口径不同' in md and '尚不能直接对比' in md
    assert '4.57%' in md and '百分点' in md
    assert 'period_unknown' not in md and 'adjustment_unknown' not in md and '调整口径未知' in md
    assert field == before


def _scored_six_dim(dims):
    """固定输入的六维评分框架（总分 50.0 → 中性震荡），供评分表断言。"""
    from src.schemas.research_framework import DimensionScore, IndicatorScore, ResearchFramework
    from src.scoring.indicators_v2 import aggregate_v2_dimensions, framework_total_v2
    from src.scoring.weights_v2 import DIMENSION_WEIGHTS_V2

    scores = aggregate_v2_dimensions({})
    dims['six_dim'] = dims['six_dim'].model_copy(update={'framework': ResearchFramework(
        dimension_total=framework_total_v2(scores),
        dimensions=[DimensionScore(
            dimension=row['dimension'], weight=DIMENSION_WEIGHTS_V2[row['dimension']],
            score=row['score'], indicators=[IndicatorScore(**item) for item in row['indicators']],
        ) for row in scores],
    )})
    return dims


_FINAL = '总评分50.0分，建议持有。论据是资金与订单。风险是毛利率回落。关注三季报披露。'
_ONE_SENTENCE = '多头排列且资金流入，短线以观察为主。'
_EXEC_SUMMARY = '批价企稳是独有前提，渠道库存去化到历史低位。'
_INV_NARRATIVE = '判断：观察。机制：缺乏催化。数据：现价与订单稳定。脆弱点：批价继续下行。'


def _manager_fixt():
    return {
        'executive_summary': _EXEC_SUMMARY,
        'thesis_points': [{'header': '现金流平台', 'body': '品牌现金流转好，成立条件是批价企稳。'}],
        'section_narratives': {'investment': _INV_NARRATIVE},
    }


def _conclusion_part(md: str) -> str:
    return md.split('## 一、结论')[1].split('## 二、盘面')[0]


def test_single_judgment_outlet_full_report_with_manager():
    """#114 复审：完整报告首屏唯一判断出口（信号一句话）；独有叙事/概括/论点
    只在结论节各一次；含总分的终读文本不进正文渲染，评分表总分保持唯一。"""
    dims = _scored_six_dim(_all_default_dims())
    dims['signal'] = dims['signal'].model_copy(update={'one_sentence': _ONE_SENTENCE})
    md = render_markdown(build_view('样本', '300260', '2026-11-20', [], dims, [],
                                    final_conclusion=_FINAL, manager=_manager_fixt()))
    front = md.split('## 一、结论')[0]
    conclusion = _conclusion_part(md)
    # 首屏展示规则判断，模型摘要和详细论点留在结论节。
    assert '核心逻辑：' + _ONE_SENTENCE in front
    assert md.count(_ONE_SENTENCE) == 1
    assert '## 综合判断' not in md and '总评分50.0分' not in md
    assert _EXEC_SUMMARY not in front and _INV_NARRATIVE not in front
    assert '■ **现金流平台。**' not in front and '核心论点' not in front
    # 引言块保留：数据截至/现价/综合评级/置信度/估值口径/章节完成状态
    assert '数据快照时间：2026-11-20' in front and '估值口径：**非估值分析' in front
    assert '评级：**' in front and '置信度：' in front and '本次章节：' not in front
    # 结论节承载独有叙事、概括和论点。
    assert conclusion.count(_INV_NARRATIVE) == 1 and conclusion.count(_EXEC_SUMMARY) == 1
    assert '核心论点' in conclusion and md.count('■ **现金流平台。**') == 1
    # issue #117 复审：终读独有内容保留——风险/核验/论据句进结论节恰好一次，
    # 评分+行动首句不重印（_FINAL 整串不再原样出现）
    assert '风险是毛利率回落。关注三季报披露。' in conclusion
    assert md.count('关注三季报披露') == 1 and md.count('论据是资金与订单') == 1
    assert _FINAL not in md
    # 评分表总分唯一展示（终读首句总分不再重印）
    assert md.count('加权总分') == 1 and '总评分' not in md
    score_section = md.split('## 五、评分表')[1].split('## 六、分项依据')[0]
    assert '**加权总分：50.0/100 —— 中性震荡**' in score_section
    assert md.count('区间标尺') == 1 and md.count('结算验证') == 1


def test_final_read_dedupe_keeps_question_modality():
    """第二十六轮：句子比较键只归一陈述句末的句号/分号——同一字面的问句是另一种语气，
    不随已展示的陈述句一起去重（经理问句也不会顶掉权威来源陈述）。"""
    dims = _scored_six_dim(_all_default_dims())
    dims['signal'] = dims['signal'].model_copy(update={'one_sentence': _ONE_SENTENCE})
    md = render_markdown(build_view('样本', '300260', '2026-11-20', [], dims, [],
                                    final_conclusion='北美订单尚未验收。北美订单尚未验收？北美订单仍待复核。北美订单仍待复核；'))
    conclusion = _conclusion_part(md)
    assert conclusion.count('北美订单尚未验收？') == 1 and conclusion.count('北美订单尚未验收。') == 1
    assert conclusion.count('北美订单仍待复核') == 1, '句号与分号仍按陈述句等价去重'


def test_conclusion_keeps_headline_question_and_comma_qualification():
    """第二十六轮：结论节正文首句与首屏判断同字面时，只有完整同一陈述句去重（首屏已显示
    一次）；同字面的问句是另一种语气、逗号后的限定不是句界，都原文保留。"""
    header = '海外供应的既有订单仍需要逐笔复核'
    evidence = '南区发货的签收单与客户的质量记录仍应逐项比对。'
    dims = _scored_six_dim(_all_default_dims())
    dims['signal'] = dims['signal'].model_copy(update={'one_sentence': header})
    for punctuation, keeps in (('？', True), ('，尤其是合同中的付款条件。', True), ('。', False)):
        body = header + punctuation + evidence
        md = render_markdown(build_view('样本', '300260', '2026-11-20', [], dims, [],
                                        manager={'section_narratives': {'investment': body}}))
        conclusion = _conclusion_part(md)
        assert evidence in conclusion, punctuation
        assert (body in conclusion) is keeps, punctuation
        if not keeps:
            assert header not in conclusion and md.count(header) == 1, '完整同句只在首屏显示一次'


def test_title_angle_shares_outlet_with_same_judgment_sentence():
    """第九轮：已显示的完整标题角度是首屏的判断句——正文叙事、概括、论点正文与终读里
    与之相同的句子（按句子比较键，只差句号也算相同）共用该出口，正文后续独有解释与
    论点标题保留；截断标题或相似但不同的正文不算同一句。"""
    thesis = '前三季度利润增长，先进封装新品订单仍待公告确认'  # 真实样本：判断句含逗号
    qualifier = '核对年报原文中经营现金流的期末附注'
    manager = {
        'title_angle': thesis,
        'section_narratives': {'investment': f'{thesis}。{qualifier}。'},
        'executive_summary': f'{thesis}。',
        'thesis_points': [{'header': '要点', 'body': f'{thesis}。'}],
    }
    dims = _scored_six_dim(_all_default_dims())
    dims['signal'] = dims['signal'].model_copy(update={'one_sentence': _ONE_SENTENCE})  # 首屏信号一句话非空
    md = render_markdown(build_view('样本', '300260', '2026-11-20', [], dims, [],
                                    final_conclusion=f'{thesis}。{qualifier}。', manager=manager))
    assert md.count(thesis) == 1 and thesis in md.splitlines()[0]  # 只作为标题出现一次
    assert md.count(_ONE_SENTENCE) == 1  # 信号一句话与标题各自登记、各自只出现一次
    assert md.count(qualifier) == 1
    assert '■ **要点。**' in md  # 论点标题保留规则不变
    # 截断标题：不算同一句，正文判断句与独有限定句各保留一次
    manager['title_angle'] = '前三季度利润增长'
    md = render_markdown(build_view('样本', '300260', '2026-11-20', [], dims, [],
                                    final_conclusion=f'{thesis}。{qualifier}。', manager=manager))
    assert md.splitlines()[0].endswith('前三季度利润增长')
    assert md.count(thesis) == 1 and md.count(qualifier) == 1


def test_title_subtitle_yields_to_same_core_logic_and_partial_passages_keep_unique():
    """第十轮：标题副题与实际核心逻辑同句（只差句号）时首屏只渲染核心逻辑，独有标题保留；
    概括与论点正文里的已展示同句按句去掉，多句里的每条独有证据与论点标题保留。"""
    thesis = '新订单尚未完成验收'
    dims = _scored_six_dim(_all_default_dims())
    dims['signal'] = dims['signal'].model_copy(update={'one_sentence': f'{thesis}。'})
    md = render_markdown(build_view('样本', '300260', '2026-11-20', [], dims, [],
                                    manager={'title_angle': thesis}))
    assert md.splitlines()[0] == '# 样本（300260）深度投研'  # 不改标题字段，只不重复渲染
    assert md.count(thesis) == 1
    md = render_markdown(build_view('样本', '300260', '2026-11-20', [], dims, [],
                                    manager={'title_angle': '新订单验收仍需跟踪'}))
    assert md.splitlines()[0].endswith('新订单验收仍需跟踪')  # 独有标题保留
    manager = {
        'title_angle': thesis,
        'executive_summary': f'{thesis}。现金流附注待核。',
        'thesis_points': [{'header': '要点', 'body': f'{thesis}。客户合同待核。'}],
    }
    md = render_markdown(build_view('样本', '300260', '2026-11-20', [], dims, [], manager=manager))
    conclusion = _conclusion_part(md)
    assert md.count(thesis) == 1
    assert conclusion.count('现金流附注待核。') == 1 and conclusion.count('客户合同待核。') == 1
    assert '■ **要点。** 客户合同待核。' in conclusion
    # 第十一轮：多句标题与核心逻辑同句时首屏只展示核心逻辑，独有后句标题继续显示
    md = render_markdown(build_view('样本', '300260', '2026-11-20', [], dims, [],
                                    manager={'title_angle': f'{thesis}。客户验收仍待公告。'}))
    assert md.splitlines()[0].endswith('客户验收仍待公告。')  # 独有后句在标题位保留
    assert md.count(thesis) == 1 and md.count('客户验收仍待公告') == 1
    # 已显示正文里同字论点标题只去标题，独有论点正文保留（同名异正文规则照旧）
    md = render_markdown(build_view('样本', '300260', '2026-11-20', [], dims, [],
                                    manager={'title_angle': thesis,
                                             'thesis_points': [{'header': thesis, 'body': '现金流附注待核。'}]}))
    assert md.count(thesis) == 1 and md.count('现金流附注待核') == 1
    assert f'■ **{thesis}' not in md  # 同字标题不再渲染成空标题行


def test_single_judgment_outlet_full_report_without_manager():
    """完整无经理稿：信号一句话不重印（结论节不再回退），含总分终读不渲染。"""
    dims = _scored_six_dim(_all_default_dims())
    dims['signal'] = dims['signal'].model_copy(update={'one_sentence': _ONE_SENTENCE})
    md = render_markdown(build_view('样本', '300260', '2026-11-20', [], dims, [],
                                    final_conclusion=_FINAL))
    front = md.split('## 一、结论')[0]
    conclusion = _conclusion_part(md)
    assert md.count(_ONE_SENTENCE) == 1 and '核心逻辑：' + _ONE_SENTENCE in front
    assert _ONE_SENTENCE not in conclusion
    assert '总评分50.0分' not in md and '核心论点' not in md
    # issue #117 复审：无经理稿路径终读独有风险/核验句同样保留（结论节一次）
    assert '风险是毛利率回落。关注三季报披露。' in conclusion
    assert _FINAL not in md
    # 结论节仍结构完整：规则回退标题、操作表、评分表（plan 默认无有效点位，
    # issue #116 审查反例 3：买卖脚注与台账编号说明仅在有有效方案时展示）
    assert '规则作战计划' in conclusion and '📌 怎么读这张表' not in conclusion
    assert '台账编号' not in conclusion


def test_single_judgment_outlet_partial_report_note_once():
    """部分报告：依据不足说明全文恰好一次（首屏），结论节/评分表不重印；
    含总分的终读不渲染；局部评分适用范围只在评分表。"""
    from data_provider.cross_source_validator import AnchorQuality, AnchorReading
    from src.schemas.deep_research_dims import FinancialFieldQuality

    dims = _scored_six_dim(_all_default_dims())
    dims['scenarios'] = dims['scenarios'].model_copy(update={
        'status': 'degraded', 'degraded_reason': '模型请求超时，未完成本维度研究',
    })
    dims['fundamental'] = dims['fundamental'].model_copy(update={
        'financial_snapshot': {'net_profit_yoy': FinancialFieldQuality(
            reading=AnchorReading("ifind", 12.22, caliber="parent_net_profit_yoy",
                                  period="2026-09-30", period_basis="YTD", unit="percentage_point"),
            quality=AnchorQuality(status="single_source"),
            rule_eligible=True,
        )},
    })
    md = render_markdown(build_view('样本', '300260', '2026-11-20', [], dims, [],
                                    final_conclusion=_FINAL))
    note = '未提供综合评级或操作建议（情景与时间层级未完成）'
    assert md.count(note) == 1
    front = md.split('## 一、结论')[0]
    conclusion = _conclusion_part(md)
    assert note in front and note not in conclusion
    assert '归母净利润同比 12.22%' in front
    assert '2026-09-30 / 年初至今累计，单源，尚未独立核验' in front
    assert '补齐影响综合判断的资料后，再复核结论' in front
    assert '总评分50.0分' not in md and '## 综合判断' not in md
    # 降级场景终读独有段不渲染（证据不完整时的结论出口是首屏降级说明）
    assert '风险是毛利率回落' not in md
    assert md.count('可用维度评分') == 1 and md.count('仅作局部研究参考') == 1
    score_section = md.split('## 五、评分表')[1].split('## 六、分项依据')[0]
    assert '**可用维度评分 50.0/100，仅作局部研究参考，不形成完整投资判断。**' in score_section
    assert '—— 中性震荡' not in score_section
    assert '未完整完成1项' not in md


def test_single_judgment_outlet_valid_valuation_report():
    """有效估值：估值口径与目标价保留在引言块，判断出口收敛行为一致。"""
    from datetime import date
    from decimal import Decimal

    from src.schemas.value_scenarios import AnalystTarget

    dims = _scored_six_dim(_all_default_dims())
    dims['signal'] = dims['signal'].model_copy(update={'one_sentence': _ONE_SENTENCE})
    dims['scenarios'] = dims['scenarios'].model_copy(update={
        'valuation_basis': 'analyst_consensus', 'target_price': 32.32,
        'analyst_target': AnalystTarget(as_of=date(2026, 11, 20), price=Decimal('32.32'),
                                        low=Decimal('30.0'), high=Decimal('35.0')),
        'expected_value': 31.5,
    })
    md = render_markdown(build_view('样本', '300260', '2026-11-20', [], dims, [],
                                    final_conclusion=_FINAL, manager=_manager_fixt()))
    front = md.split('## 一、结论')[0]
    assert '机构目标价综合值：**32.32 元**' in front
    assert md.count(_ONE_SENTENCE) == 1 and '总评分50.0分' not in md
    assert _EXEC_SUMMARY not in front and '## 综合判断' not in md
    assert md.count('加权总分') == 1


def test_exact_duplicate_passage_renders_once_with_front_page_priority():
    """#114 复审三：同一句在信号/叙事/概括/论点四处复述，局部 exact 去重后
    只渲染一次（首屏优先），另一段独有说明保留；禁用模糊相似度。"""
    dup = '现金流由营运改善驱动。'
    unique_note = '渠道库存去化到历史低位是独有观察。'
    dims = _scored_six_dim(_all_default_dims())
    dims['signal'] = dims['signal'].model_copy(update={'one_sentence': dup})
    manager = {
        'executive_summary': dup,
        'thesis_points': [
            {'header': '营运改善', 'body': dup},
            {'header': '独有说明', 'body': unique_note},
        ],
        'section_narratives': {'investment': dup},
    }
    md = render_markdown(build_view('样本', '300260', '2026-11-20', [], dims, [],
                                    final_conclusion=_FINAL, manager=manager))
    assert md.count(dup) == 1
    assert '核心逻辑：' + dup in md
    assert unique_note in md
    assert '■ **独有说明。**' in md
    assert _FINAL not in md


# ---------------------------------------------------------------------------
# issue #117：分项重复收敛——首屏财务快照归入基本面、附录重复索引移除、
# 资金/技术指标摘要不再重复研究员正文
# ---------------------------------------------------------------------------


def test_front_financial_snapshot_merges_into_fundamental_section():
    """首屏财务快照整节移除；ROE/增速四项由基本面分节盈利/成长质量承载
    （同一 profitability/growth_quality 源），PE/PB/市值（单位+评价）落
    基本面估值快照行，评分采用期核验表保持共享模板不动。"""
    dims = _all_default_dims()
    dims['fundamental'] = dims['fundamental'].model_copy(update={
        'profitability': {'roe': {'value': 7.9, 'label': '偏弱'}},
        'valuation_detail': {'pe_ttm': 51.0, 'pb': 4.2, 'market_cap': 23500000000, 'assessment': '估值偏高'},
    })
    md = render_markdown(build_view('样本', '300260', 'fixture', [], dims, []))
    front = md.split('## 一、结论')[0]
    fundamental = split_dim_sections(md)['fundamental']
    assert '## 财务快照' not in md
    assert '| ROE |' not in front
    assert 'ROE（净资产收益率）：7.9%（评价：偏弱）' in fundamental
    assert '估值快照' in fundamental and '最新披露期' not in fundamental
    assert 'PE(TTM)：51.00 倍' in fundamental and 'PB：4.20 倍' in fundamental
    assert '市值：235.00 亿元' in fundamental and '估值评价：估值偏高' in fundamental


def test_valuation_snapshot_defers_to_same_value_quality_readings():
    """核验表已有同口径同值 PE/PB 采用读数（新报告两者同源 obtained，协创
    19.19 类真实样例）时由核验表承载，估值快照不再重复；不同口径独有数值、
    市值与评价保留；快照不宣称未取得的报告期。"""
    from src.deep_research_dims.fundamental_dim import build_fundamental_dim
    from src.deep_research_dims.render import _valuation_snapshot
    from tests.test_f1_financial_quality import context

    dim = build_fundamental_dim(context({'pe_ratio': 19.19, 'pb_ratio': 2.1}))
    assert dim.valuation_detail['pe_ttm'] == dim.data_quality.fields['pe_ratio'].reading.value
    md = _valuation_snapshot(dim)
    assert 'PE(TTM)：' not in md and 'PB：' not in md
    assert '市值：' not in md and '未提供报告期' not in md
    assert '最新披露期' not in md and '估值评价：' in md
    legacy = _valuation_snapshot(dim.model_copy(update={
        'valuation_detail': {**dim.valuation_detail, 'pe_ttm': 25.0},
    }))
    assert 'PE(TTM)：25.00 倍' in legacy and 'PB：' not in legacy



def test_valuation_snapshot_keeps_loss_note_without_claiming_market_cap() -> None:
    from src.deep_research_dims.fundamental_dim import build_fundamental_dim
    from src.deep_research_dims.render import _valuation_snapshot
    from tests.test_f1_financial_quality import context

    snapshot = _valuation_snapshot(build_fundamental_dim(context({"pe_ratio": -5.0})))

    assert "亏损不适用" in snapshot
    assert "市值" not in snapshot


def test_valuation_snapshot_keeps_legacy_valuation_without_quality_readings():
    """无核验读数的旧载荷估值（data_quality 缺席）：PE/PB 独有数值保留在
    估值快照，零值按数值呈现，空估值不渲染。"""
    from src.deep_research_dims.render import _valuation_snapshot
    from src.schemas.deep_research_dims import FundamentalDim

    md = _valuation_snapshot(FundamentalDim().model_copy(update={
        'valuation_detail': {'pe_ttm': 0, 'pb': 0.0, 'market_cap': 0, 'assessment': '零值口径'},
    }))
    assert 'PE(TTM)：0.00 倍' in md and 'PB：0.00 倍' in md and '市值：0.00 亿元' in md
    assert '数据缺失' not in md and '估值评价：零值口径' in md
    assert '以上方财务核验表为准' not in md
    gaps = _valuation_snapshot(FundamentalDim().model_copy(update={
        'valuation_detail': {'pe_ttm': None, 'pb': '缺失', 'market_cap': None},
    }))
    assert 'PE(TTM)' not in gaps and 'PB：' not in gaps
    assert gaps == ''
    assert _valuation_snapshot(FundamentalDim()) == ''


def test_front_pe_bit_removed_same_source_multiple_converges_to_fundamental():
    """完整构造（真实 build_fundamental_dim + build_scenarios_dim 同源 PE 19.19）
    经正常渲染入口：首屏不再复述缩位倍数，财务核验表承载采用读数一次。"""
    from src.deep_research_dims.fundamental_dim import build_fundamental_dim
    from src.deep_research_dims.scenarios_dim import build_scenarios_dim
    from tests.test_f1_financial_quality import context

    ctx = context({'pe_ratio': 19.19, 'pb_ratio': 2.1})
    dims = _all_default_dims()
    dims['fundamental'] = build_fundamental_dim(ctx)
    dims['scenarios'] = build_scenarios_dim(ctx, current_price=31.0)
    assert dims['scenarios'].current_pe_ttm == 19.19
    md = render_markdown(build_view('样本', '300260', '2026-11-20', [], dims, []))
    fundamental = split_dim_sections(md)['fundamental']
    assert 'PE(TTM)：19.2 倍' not in md and 'PB：2.1 倍' not in md
    assert md.count('19.19 倍') == 1 and '19.19 倍' in fundamental  # 核验表唯一倍数出口


def test_negative_pe_loss_note_kept_in_fundamental_section():
    """负 PE 的「亏损不适用」独有口径由基本面估值快照承载（首屏 PE/PB 条删除后
    主干不丢失该口径），原始读数仍按数值呈现。"""
    dims = _all_default_dims()
    dims['fundamental'] = dims['fundamental'].model_copy(update={
        'valuation_detail': {'pe_ttm': -3.2, 'pb': 2.1, 'market_cap': 10000000000,
                             'assessment': '亏损股按 PB 口径评估'},
    })
    md = render_markdown(build_view('样本', '300260', 'fixture', [], dims, []))
    front = md.split('## 一、结论')[0]
    fundamental = split_dim_sections(md)['fundamental']
    assert 'PE：亏损不适用' not in front and 'PB：2.1 倍' not in front
    assert 'PE(TTM)：-3.20 倍' in fundamental  # 原始读数按数值呈现
    assert 'PE：亏损不适用（TTM 净利润为负，市盈率倍数无意义）' in fundamental
    assert '估值评价：亏损股按 PB 口径评估' in fundamental


def test_appendix_drops_duplicate_subreport_index_but_keeps_per_section_entries():
    """附录重复子报告索引移除；分项章节入口（查看/下载文字定位）保留，
    Markdown/PDF 沿既有链接定位子报告。"""
    dims = _all_default_dims()
    md = render_markdown(build_view('样本', '300260', 'fixture', [], dims, [], report_id='r117'))
    assert '## 附录' in md
    assert '子报告下载索引' not in md
    fundamental = split_dim_sections(md)['fundamental']
    assert '/api/v1/deep-research/reports/r117/dims/fundamental' in fundamental
    assert '本维度详细报告' in fundamental and '?download=1' in fundamental


def test_capital_technical_indicator_summaries_do_not_repeat_researcher_body():
    """资金/技术分节：basis=llm 且摘要恰为研究员叙述前缀截断的指标行不再
    重复渲染（叙述与评分依据保留：叙述在节首一次，评分在评分表）；规则
    摘要（罗盘/缠论规则回退）保留；情绪面同形态不属本次范围、原样保留。"""
    from src.schemas.research_framework import DimensionScore, IndicatorScore, ResearchFramework

    capital_narr = '主力资金连续两日净流入，融资余额抬升，量价配合尚可。'
    technical_narr = '日线多头排列，回踩 MA20 附近获得支撑。'
    dims = _all_default_dims()
    dims['capital'] = dims['capital'].model_copy(update={'narrative': capital_narr})
    dims['technical'] = dims['technical'].model_copy(update={'narrative': technical_narr})
    dims['sentiment'] = dims['sentiment'].model_copy(update={'narrative': '机构评级以增持为主。'})
    dims['six_dim'] = dims['six_dim'].model_copy(update={'framework': ResearchFramework(
        dimension_total=50.0, scoring_version='v2', dimensions=[
            DimensionScore(dimension='资金面', weight=0.15, score=60.0, indicators=[
                IndicatorScore(name='资金流向', score=60.0, weight=1.0, basis='llm', summary=capital_narr[:200]),
            ]),
            DimensionScore(dimension='技术面', weight=0.15, score=55.0, indicators=[
                IndicatorScore(name='缠论结构', score=55.0, weight=0.5, basis='llm', summary=technical_narr[:200]),
                IndicatorScore(name='周线罗盘', score=50.0, weight=0.5, basis='rule', summary='周线多头（EMA50 上穿 EMA200）'),
            ]),
            DimensionScore(dimension='情绪面', weight=0.1, score=58.0, indicators=[
                IndicatorScore(name='机构观点', score=58.0, weight=1.0, basis='llm', summary='机构评级以增持为主。'),
            ]),
        ],
    )})
    md = render_markdown(build_view('样本', '300260', 'fixture', [], dims, []))
    capital = split_dim_sections(md)['capital']
    technical = split_dim_sections(md)['technical']
    sentiment = split_dim_sections(md)['sentiment']
    assert capital.count(capital_narr) == 1
    assert '资金流向' not in capital
    assert technical.count(technical_narr) == 1
    assert '缠论结构' not in technical
    assert '周线多头（EMA50 上穿 EMA200）' in technical
    assert '机构观点' in sentiment and '机构评级以增持为主' in sentiment


def test_model_timeout_with_acquired_facts_does_not_claim_source_is_unconnected():
    from src.schemas.deep_research_dims import RetainedFact
    from src.schemas.research_framework import DimensionScore, IndicatorScore, ResearchFramework
    from src.scoring.indicators_v2 import aggregate_v2_dimensions, framework_total_v2
    from src.scoring.weights_v2 import DIMENSION_WEIGHTS_V2
    from src.deep_research_dims.render import split_dim_sections

    dims = _all_default_dims()
    scores = aggregate_v2_dimensions({})
    dims['six_dim'] = dims['six_dim'].model_copy(update={'framework': ResearchFramework(
        dimension_total=framework_total_v2(scores),
        dimensions=[DimensionScore(
            dimension=row['dimension'], weight=DIMENSION_WEIGHTS_V2[row['dimension']],
            score=row['score'], indicators=[IndicatorScore(**item) for item in row['indicators']],
        ) for row in scores],
    )})
    fact = RetainedFact(tool='get_capital_flow', label='5交易日主力净流入', value='124384302.0',
                        source='choice', period='2026-10-15', unit='CNY / CNY', qualification='unverified')
    dims['capital'] = dims['capital'].model_copy(update={
        'status': 'degraded', 'degraded_reason': '模型请求超时，未完成本维度研究',
        'retained_facts': [fact],
    })
    before = dims['six_dim'].model_dump()
    md = render_markdown(build_view('样本', '300260', 'fixture', [], dims, []))
    assert '尚未接线' not in md
    assert '当前未形成可用于该项评分的输入' in md
    capital = split_dim_sections(md)['capital']
    assert '模型请求超时' in capital and '124384302.0' in capital
    assert '人民币 / 人民币' not in capital
    assert '人民币' in capital and 'choice' in capital and '2026-10-15' in capital
    assert dims['capital'].retained_facts[0] == fact and fact.unit == 'CNY / CNY'
    assert dims['six_dim'].model_dump() == before


def test_scenarios_only_keeps_stage0_pe_when_fundamental_skipped():
    """#117 复审：仅选情景维度时（F1 主动未选，核验表与估值快照都不渲染），
    build_scenarios_dim 从阶段 0 共享事实取得的合法 TTM PE 在情景/估值节保留
    一次并按已知口径标注；首屏不加回该字段；F1 完整且核验表承载同值时不重复。"""
    from src.deep_research_dims.scenarios_dim import build_scenarios_dim
    from tests.test_f1_financial_quality import context

    ctx = context({'pe_ratio': 19.19, 'pb_ratio': 2.1})
    dims = _all_default_dims()
    dims['fundamental'] = dims['fundamental'].model_copy(update={'status': 'skipped'})
    dims['scenarios'] = build_scenarios_dim(ctx, current_price=31.0)
    assert dims['scenarios'].current_pe_ttm == 19.19
    md = render_markdown(build_view('样本', '300260', '2026-11-20', [], dims, []))
    front = md.split('## 一、结论')[0]
    worldview = md.split('## 三、走势')[1].split('## 四、')[0]
    assert 'PE(TTM)：19.19 倍（阶段 0 快照口径，本节未列核验明细）' in worldview
    assert '19.19 倍' not in front  # 首屏不加回
    # F1 完整且核验表同值承载时，情景节不重复印（核验表唯一倍数出口）
    from src.deep_research_dims.fundamental_dim import build_fundamental_dim
    dims_full = _all_default_dims()
    dims_full['fundamental'] = build_fundamental_dim(ctx)
    dims_full['scenarios'] = build_scenarios_dim(ctx, current_price=31.0)
    md_full = render_markdown(build_view('样本', '300260', '2026-11-20', [], dims_full, []))
    assert md_full.count('19.19 倍') == 1


def test_scenarios_pe_zero_shows_value_negative_keeps_loss_caliber():
    """#117 既有保护：零 PE 按数值呈现（与估值快照同一纪律），负 PE 沿用
    「亏损不适用」口径不冒充有效倍数；非数值/缺失不渲染。"""
    from src.deep_research_dims.render import _scenarios_pe_line

    dims = _all_default_dims()
    zero = _scenarios_pe_line(dims['scenarios'].model_copy(update={'current_pe_ttm': 0.0}), dims['fundamental'])
    assert zero == '- PE(TTM)：0.00 倍（阶段 0 快照口径，本节未列核验明细）'
    negative = _scenarios_pe_line(dims['scenarios'].model_copy(update={'current_pe_ttm': -3.2}), dims['fundamental'])
    assert 'PE(TTM)：-3.20 倍（TTM 净利润为负，市盈率倍数无意义）' in negative
    assert _scenarios_pe_line(dims['scenarios'], dims['fundamental']) == ''  # 默认 None


def test_missing_current_price_with_target_keeps_history_but_not_as_front_price():
    """缺现价而已有机构参考价（真实 builders：quote 空 + 历史收盘回退 +
    Choice 目标价）——首屏现价明确不可用、不以回退收盘计算参考价差，
    与信号降级原因不再互相矛盾；机构目标价与历史收盘证据保留（规则表
    对照行标历史收盘参考）；正常有现价报告行为不变。"""
    from src.deep_research_dims.context import SharedContext
    from src.deep_research_dims.data_dim import build_data_dim
    from src.deep_research_dims.scenarios_dim import build_scenarios_dim
    from src.deep_research_dims.signal_dim import build_signal_dim

    def _builders(quote: dict[str, Any]):
        ctx = SharedContext(stock_code='300398', stock_name='飞凯材料', as_of='2026-12-03T15:00:00')
        ctx.quote = quote
        ctx.history = [
            {'date': f'2026-11-{1 + i:02d}', 'close': 20.0, 'high': 20.4, 'low': 19.6, 'volume': 1000}
            for i in range(27)
        ]
        ctx.fundamental = {'research': {
            'source': 'choice', 'as_of': '2026-12-03', 'target_window_days': 180,
            'targets': {'RATINGTARGETPRICE': 25.0, 'RATINGTARGETPRICEMIN': 22.0, 'RATINGTARGETPRICEMAX': 28.0},
        }}
        data = build_data_dim(ctx)
        scenarios = build_scenarios_dim(ctx, current_price=None)
        signal = build_signal_dim(
            ctx,
            {'status': 'ok', 'conclusion': {'action': '观察'}},
            {'status': 'ok', 'expected_value': None, 'target_price': scenarios.target_price,
             'valuation_basis': scenarios.valuation_basis, 'probability_sum': scenarios.probability_sum},
        )
        return data, scenarios, signal

    data, scenarios, signal = _builders({})
    assert data.perspective.price_position.current_price == 20.0  # 历史收盘回退保留
    assert signal.status == 'degraded' and signal.target_price == 25.0
    assert '当前价格缺失或无效' in (signal.degraded_reason or '')
    dims = _all_default_dims()
    dims['data'], dims['scenarios'], dims['signal'] = data, scenarios, signal
    md = render_markdown(build_view('飞凯材料', '300398', '2026-12-03T15:00:00', [], dims, []))
    front = md.split('## 一、结论')[0]
    assert '现价：**' not in front
    assert '｜ 参考价差：' not in front  # 回退收盘不计算/渲染价差段
    assert '机构目标价综合值：**25.0 元**' in front  # 真实机构目标价保留
    assert '当前价格缺失或无效，无法计算参考价差' in front
    # 历史行情证据保留：DataDim 叙述/统计中的收盘仍可见，规则对照行标非现价
    from src.deep_research_dims.manager_writeup import plan_has_valid_points
    from src.deep_research_dims.render import _rule_plan_table
    from src.schemas.report_schema import SniperPoints, PositionStrategy
    dims['plan'] = dims['plan'].model_copy(update={
        'sniper_points': SniperPoints(ideal_buy=18.0, secondary_buy=17.0, stop_loss=16.0, take_profit=24.0),
        'position_strategy': PositionStrategy(suggested_position='观察', entry_plan='条件买入', risk_control='风控'),
    })
    table = _rule_plan_table(
        dims['plan'], data, signal, dims['conclusion'], False, plan_has_valid_points(dims['plan']),
        historical_price_row=True,
    )
    price_row = next(row for row in table if row['item'].startswith('历史收盘参考'))
    assert price_row['detail'] == '20.0'
    # signal 主动未选 + 同输入（真实 builders：quote 空 + 回退收盘 20 + 目标价 25）：
    # 现价以阶段 0 已采用行情价为唯一事实来源（透传真值，不逐个补 signal
    # 状态）——同一组
    # dims 换 skipped signal，首屏同样不可用、无价差；机构目标价保留。
    data_skip, scenarios_skip, _ = _builders({})
    dims_skip = _all_default_dims()
    dims_skip['data'], dims_skip['scenarios'] = data_skip, scenarios_skip
    dims_skip['signal'] = dims_skip['signal'].model_copy(update={'status': 'skipped'})
    md_skip = render_markdown(build_view('飞凯材料', '300398', '2026-12-03T15:00:00', [], dims_skip, [],
                                         adopted_quote_price=None))
    front_skip = md_skip.split('## 一、结论')[0]
    assert '现价：**' not in front_skip
    assert '｜ 参考价差：' not in front_skip
    assert '机构目标价综合值：**25.0 元**' in front_skip
    assert '置信度：' not in front_skip and '本次未选择生成信号维度' in front_skip
    # 显式传真值形态：缺现价报告同一断言（orchestrator 传入路径的等价入口）
    dims_p = _all_default_dims()
    dims_p['data'], dims_p['scenarios'], dims_p['signal'] = data, scenarios, signal
    md_p = render_markdown(build_view('飞凯材料', '300398', '2026-12-03T15:00:00', [], dims_p, [],
                                      adopted_quote_price=None))
    assert '现价：**' not in md_p.split('## 一、结论')[0]
    # 正常有现价：同一 builders 换有效实时行情，首屏现价/价差照常
    data_ok, scenarios_ok, signal_ok = _builders({'price': 21.0, 'field_meta': {
        'current_price': {'source': 'ifind', 'fetched_at': '2026-12-03T14:59:00+08:00', 'observed_at': '2026-12-03 14:59:00'},
    }})
    assert signal_ok.status == 'ok'
    dims_ok = _all_default_dims()
    dims_ok['data'], dims_ok['scenarios'], dims_ok['signal'] = data_ok, scenarios_ok, signal_ok
    md_ok = render_markdown(build_view('飞凯材料', '300398', '2026-12-03T15:00:00', [], dims_ok, [],
                                       adopted_quote_price=21.0))
    front_ok = md_ok.split('## 一、结论')[0]
    assert '现价：**21.0**' in front_ok and '参考价差：**19.0%**' in front_ok
    assert '历史收盘参考' not in md_ok


def test_choice_target_gap_cascade_shown_once_in_worldview_section():
    """issue #115 复审：Choice 目标价源错误的同一缺口与影响（真 builders：
    choice 无 targets → 情景/信号同源级联降级）只在「三、走势」保留完整主因
    与受影响章节一次；首屏核心逻辑与附录信号行按同源匹配剥级联改简短回指，
    独有原因文本保留；走势未选（skipped）时首屏保留完整主因作真实落点。"""
    from src.deep_research_dims.context import SharedContext
    from src.deep_research_dims.scenarios_dim import VALUATION_CASCADE, build_scenarios_dim
    from src.deep_research_dims.signal_dim import build_signal_dim

    ctx = SharedContext(stock_code='300857', stock_name='协创数据', as_of='2026-11-28T15:00:00')
    ctx.quote = {'price': 13.0}
    ctx.history = [
        {'date': f'2026-11-{1 + i:02d}', 'close': 13.0, 'high': 13.4, 'low': 12.6, 'volume': 1000}
        for i in range(27)
    ]
    ctx.fundamental = {'research': {'source': 'choice', 'as_of': '2026-11-28', 'target_window_days': 180, 'targets': {}}}
    scenarios = build_scenarios_dim(ctx, current_price=13.0)
    assert scenarios.status == 'degraded'
    assert (scenarios.degraded_reason or '').endswith(f'。{VALUATION_CASCADE}')
    signal = build_signal_dim(
        ctx,
        {'status': 'degraded', 'conclusion': {'action': '观察'}},
        {'status': 'degraded', 'expected_value': None, 'target_price': None,
         'valuation_basis': scenarios.valuation_basis, 'probability_sum': scenarios.probability_sum},
    )
    assert signal.status == 'degraded'
    assert (signal.degraded_reason or '').endswith(f'。{VALUATION_CASCADE}')

    dims = _all_default_dims()
    dims['scenarios'], dims['signal'] = scenarios, signal
    md = render_markdown(build_view('协创数据', '300857', '2026-11-28T15:00:00', [], dims, []))
    cascade = '主缺口及受影响章节：缺少可追溯目标价'
    # 完整主因与受影响章节只在走势一处（同源级联精确匹配，非全文字符串替换）
    assert md.count(cascade) == 1
    worldview = md.split('## 三、走势')[1].split('## 四、')[0]
    assert 'Choice 在截至日期的近180日窗口未提供机构目标价' in worldview
    # 首屏核心逻辑与附录信号行：独有原因保留、级联改简短回指
    front = md.split('## 一、结论')[0]
    assert '未提供综合评级或操作建议（估值依据不足；主缺口与受影响章节见「三、走势」）' in front
    assert cascade not in front
    assert md.count('主缺口与受影响章节见「三、走势」') == 1

    # 走势未选（skipped）：无走势落点时首屏保留完整主因与受影响章节
    dims_skip = _all_default_dims()
    dims_skip['scenarios'] = dims_skip['scenarios'].model_copy(update={'status': 'skipped'})
    dims_skip['signal'] = signal
    md_skip = render_markdown(build_view('协创数据', '300857', '2026-11-28T15:00:00', [], dims_skip, []))
    front_skip = md_skip.split('## 一、结论')[0]
    assert cascade in front_skip
    assert '估值依据不足。' in front_skip


@pytest.mark.parametrize(
    'final_read, kept, dropped',
    [
        # 混合首句：总评分与综合动作按整条子句剥除、独有风险保留；可执行指令及其
        # 触发条件去掉；两个核验保留
        ('总评分50分，建议持有，但核心风险是存量订单集中在一个客户。单位毛利稳定。'
         '建议观察未来订单交付。跌破20元，立即卖出。建议在确认客户名单后复核订单。',
         ['核心风险是存量订单集中在一个客户。', '单位毛利稳定。', '建议观察未来订单交付。',
          '建议在确认客户名单后复核订单。'],
         ['总评分50分', '建议持有', '跌破20元', '立即卖出']),
        # 动作陈述由 _PLAN_ACTION_DESC 导出：「建议开始分批买入」随总分剥除，独有风险保留
        ('总评分50分，建议开始分批买入，但核心风险是存量订单集中在一个客户。',
         ['核心风险是存量订单集中在一个客户。'], ['总评分50分', '建议开始分批买入']),
        # 不是总评分/综合动作陈述：句中时刻、第三方作主语的建议、带研究宾语的核验
        # 建议、标签后的研究建议、维度分；总分括注里的研究说明保留（区间标签随总分去掉）
        ('风险是14时30分的材料只覆盖一家子公司。', ['风险是14时30分的材料只覆盖一家子公司。'], []),
        ('风险在于供应商建议继续持有库存。', ['风险在于供应商建议继续持有库存。'], []),
        ('建议观察新订单兑现进度。', ['建议观察新订单兑现进度。'], []),
        ('操作建议：等待审计公示后复核订单范围。', ['等待审计公示后复核订单范围。'], []),
        ('情报评分60分。', ['情报评分60分。'], []),
        ('综合评分50分（量化依据薄弱，毛利率未复核），建议持有。',
         ['量化依据薄弱，毛利率未复核。'], ['综合评分50分', '建议持有']),
        ('该股总评分50分（中性震荡），建议持有。最大风险是客户集中。',
         ['最大风险是客户集中。'], ['总评分50分', '（中性震荡）', '建议持有']),
        # 风险+行动混合句：只剥明确独立的动作子句
        ('主要风险来自对单一客户的依赖，建议持有。', ['主要风险来自对单一客户的依赖。'], ['建议持有']),
        # 明确执行指令连同相连触发与条件主语去掉（含跨分号），相邻研究句段保留
        ('核心判断偏多，若跌破20元立即退出。', ['核心判断偏多。'], ['跌破20元', '立即退出']),
        ('如果毛利率企稳，则在28元重新建仓。', [], ['如果毛利率企稳', '重新建仓']),
        ('核验订单，跌破20元；立即退出。', ['核验订单。'], ['跌破20元', '立即退出']),
        ('立即卖出。', [], ['立即卖出']),
        ('建议买入。', [], ['建议买入']),
        ('加仓至4%。', [], ['加仓至4%']),
        # 裸动作陈述与声明式动作陈述（整条子句）；固定结论表述「观察与条件跟踪」随声明消耗
        ('先观望。', [], ['先观望']),
        ('综合结论：行动保持观察与条件跟踪，下一步关注年报披露与订单落地数据。',
         ['下一步关注年报披露与订单落地数据。'], ['综合结论', '行动保持观察', '条件跟踪']),
        # 以完整已知陈述为消耗边界：分离出的余文保全（不靠研究动词白名单），
        # 括注跟所属声明走，其中的交易指令交由执行指令边界判定
        ('总评分为50分且订单仍未验收。', ['订单仍未验收。'], ['总评分']),
        ('行动：观望并建议复核年报订单。', ['建议复核年报订单。'], ['行动：观望']),
        ('总评分50分（毛利率未复核）且建议持有。', ['毛利率未复核。'], ['总评分50分', '建议持有']),
        ('总评分50分且建议卖出。', [], ['总评分50分', '建议卖出']),
        # 括注不是直通出口：括注里的交易指令由同一执行区间入口清理；
        # 括注证据只在整条陈述确认被消耗后计入，不与原文重复显示
        ('总评分50分（请立即退出）。', [], ['立即退出']),
        ('总评分50分（建议在28元重新建仓）。', [], ['重新建仓', '28元']),
        ('总评分50分（立即卖出全部持仓）且订单仍未验收。', ['订单仍未验收。'], ['立即卖出']),
        ('总评分50分（跌破20元立即卖出）且订单仍未验收。', ['订单仍未验收。'], ['立即卖出']),
        # 第二条陈述未整条被消耗：其括注留在原文里，不作为提取证据重复显示
        ('总评分50分（量化证据弱）且行动：观望（仍无订单）预计延期。',
         ['量化证据弱', '仍无订单'], []),
        # 嵌套括注里的父级指令不漏，括注内描述执行参数的从属内容不作为新建议
        ('总评分50分（立即卖出（执行时段上午））且北美订单尚未验收。', ['北美订单尚未验收。'], ['立即卖出']),
        ('四季报仍待复核（立即退出（仅按收盘价）），北美订单尚未验收。',
         ['四季报仍待复核', '北美订单尚未验收'], ['立即退出']),
        # 整句切分只在括号外进行：括注里的句读不拆散括注；陈述后连续的成对括注一次消费
        # （区间标签随总分去掉，其余是证据），嵌套括注里的指令不漏、事实保留
        ('北美订单尚未验收（立即卖出。），抽样单据待获取。',
         ['北美订单尚未验收', '抽样单据待获取'], ['立即卖出']),
        ('立即卖出（北美订单尚未验收。抽样单据待获取）。',
         ['北美订单尚未验收', '抽样单据待获取'], ['立即卖出', '待获取）']),
        ('立即卖出（北美订单尚未验收（抽样单据待获取。应在28元卖出））且四季报仍待复核。',
         ['北美订单尚未验收', '抽样单据待获取', '四季报仍待复核'], ['立即卖出', '28元']),
        ('总评分50分（北美订单尚未验收（抽样单据待获取））且四季报仍待复核。',
         ['北美订单尚未验收', '抽样单据待获取', '四季报仍待复核'], ['总评分50分']),
        ('总评分50分（中性震荡）（北美订单尚未验收）', ['北美订单尚未验收'], ['总评分50分', '（中性震荡）']),
        # 区间标签后紧跟括注且余文只有括注：去掉标签，保留内层独有证据
        ('总评分50分（中性震荡（抽样单据待获取））且四季报仍待复核。',
         ['抽样单据待获取', '四季报仍待复核'], ['总评分50分', '中性震荡（']),
        # 区间标签后是冒号括注（「中性震荡：客户合同待核」）：标签剥除，冒号后独有证据保留
        ('总评分50分（中性震荡：客户合同待核）。', ['客户合同待核。'], ['总评分50分', '中性震荡：']),
        # 第十一轮复审：标签后逗号是同一明确语义的低歧义结构分隔符
        ('总评分50分（中性震荡，客户合同待核）。', ['客户合同待核。'], ['总评分50分', '中性震荡，']),
        # 区间标签里多个括注与顶层括注共用同一证据连接：自带终止句读（问号）其后
        # 不叠加分隔符，不出现「？」与「，」的重复标点
        ('总评分50分（中性震荡（合同是否完成？）（订单尚未验收。））。',
         ['合同是否完成？', '订单尚未验收。'], ['总评分50分', '中性震荡（', '？，']),
        # 括注证据自带的问号/句号保真，其后不叠加外壳分隔符；相邻括注之间不重复标点
        ('总评分50分（客户续约是否完成？）。', ['客户续约是否完成？'], ['总评分50分', '？。']),
        ('总评分50分（订单尚未验收。）（附注待核）。', ['订单尚未验收。', '附注待核'], ['总评分50分', '。，']),
        # 剥掉陈述外壳后括注里是多个已展示的完整句：最终输出前逐句比较，各句只出现一次
        ('北美订单尚未验收。抽样单据待获取。总评分50分（北美订单尚未验收。抽样单据待获取）。',
         ['北美订单尚未验收。', '抽样单据待获取。'], ['总评分50分']),
        # 被核验的是第三方行为的客观事实时不是持有指令
        ('核验基金解禁后持有至2026年 年报披露。', ['核验基金解禁后持有至2026年 年报披露。'], []),
        ('核验该基金是否于限售解禁后持有至年报披露。', ['核验该基金是否于限售解禁后持有至年报披露。'], []),
        # 第十一轮：主体只修饰核验材料（公告/研报/增持公告）时余下的持有仍是读者指令
        ('核验基金公告后持有至年报。', [], ['持有至年报']),
        ('核对机构研报后持有至年报。', [], ['持有至年报']),
        ('核验大股东增持公告后继续持有至年报。', [], ['持有至年报']),
        ('北美订单尚未验收且立即卖出并清仓并持有至2026年 年报披露。', ['北美订单尚未验收'], ['立即卖出', '清仓', '持有至']),
        ('立即卖出（仅按收盘价（14:55后））（北美订单尚未验收）。', ['北美订单尚未验收'], ['立即卖出', '按收盘价', '14:55']),
        # 动作后的括注研究保留（相邻执行参数括注任意顺序、嵌套事实）；串联动作承接读者
        # 指令语境；带主语的历史行为不是指令；全角句点与其他句读同样处理
        ('跌破20元立即退出（北美订单尚未验收）。', ['北美订单尚未验收。'], ['立即退出']),
        ('北美订单尚未验收，跌破20元立即止损并清仓。', ['北美订单尚未验收。'], ['止损', '清仓']),
        ('买入并持有至年报且北美订单尚未验收。', ['北美订单尚未验收。'], ['持有至年报']),
        ('该基金在28元买入并持有至年报。', ['该基金在28元买入并持有至年报。'], []),
        # 未改写的句子沿用原句读（全角句点）
        ('北美订单尚未验收．立即退出。', ['北美订单尚未验收．'], ['立即退出']),
        ('立即卖出（仅按收盘价）（北美订单尚未验收）。', ['北美订单尚未验收。'], ['立即卖出', '仅按收盘价']),
        ('立即卖出（北美订单尚未验收（抽样单据待获取））。',
         ['北美订单尚未验收', '抽样单据待获取'], ['立即卖出']),
        ('立即卖出（在28元成交的是基金原有仓位）。', ['在28元成交的是基金原有仓位。'], ['立即卖出']),
        # 带价格的机构历史事实不是指令
        ('该基金已在28元卖出。', ['该基金已在28元卖出。'], []),
        ('公司上季度在28元买入。', ['公司上季度在28元买入。'], []),
        ('控股股东在28元重新建仓。', ['控股股东在28元重新建仓。'], []),
        # 完整连词「以及/并且」与单字连词同样处理
        ('总评分为50分以及订单仍未验收。', ['订单仍未验收。'], ['总评分', '以及']),
        ('总评分50分并且订单仍未验收。', ['订单仍未验收。'], ['总评分', '且订单']),
        ('总评分为50分以及建议持有。', [], ['总评分', '建议持有']),
        # 自然语言研究不以裸词拒绝：采购、买方卖方角色、陈述主体的历史持仓
        ('风险是经销商推迟购买设备，须复核终端订单。', ['风险是经销商推迟购买设备，须复核终端订单。'], []),
        ('建议复核前五大客户的购买记录。', ['建议复核前五大客户的购买记录。'], []),
        ('卖方评级上调至买入，买方调研增加。', ['卖方评级上调至买入，买方调研增加。'], []),
        ('大股东减持至4%。', ['大股东减持至4%。'], []),
        ('股东以12.5元买入。', ['股东以12.5元买入。'], []),
        # 总分/动作陈述后的括注是独有证据，只保留括注；声明动作之后只保留以核验动词起首
        # 的后续研究；并列连词连接的复合陈述与明确同义声明一并去掉
        ('综合评分50分（量化依据薄弱，毛利率未复核）。', ['量化依据薄弱，毛利率未复核。'], ['综合评分50分']),
        ('总评分50分，建议持有（毛利率尚未复核）。', ['毛利率尚未复核。'], ['总评分50分', '建议持有']),
        ('总评分50分，行动建议：持有（前五大客户订单还未验收）。',
         ['前五大客户订单还未验收。'], ['总评分50分', '行动建议']),
        ('行动：观望并核验年报订单。', ['核验年报订单。'], ['行动：观望']),
        ('总得分50分。综合行动为继续持有。', [], ['总得分50分', '继续持有']),
        ('总评分为50分且建议持有，订单仍未验收。', ['订单仍未验收。'], ['总评分为50分', '建议持有']),
        # 标点保真：数字内的千分位分隔不因重接而改变
        ('总评分50分，担保敞口为1,500.5万元。建议核验担保期限。',
         ['担保敞口为1,500.5万元。建议核验担保期限。'], ['总评分50分', '1，500']),
        # 交易动词带宾语/口令、触发后的「建议」、固定路径语句、模拟交易点位与「建议持有至」
        ('核验三季报原文；跌破20元，立即卖出全部持仓。', ['核验三季报原文。'], ['跌破20元', '卖出全部持仓']),
        ('核验订单；跌破20元，无条件退出。', ['核验订单。'], ['跌破20元', '无条件退出']),
        ('核验订单，跌破20元，执行止损纪律。', ['核验订单。'], ['跌破20元', '执行止损纪律']),
        ('核验订单，跌破20元，建议退出。', ['核验订单。'], ['跌破20元', '建议退出']),
        ('跌破止损位无条件执行。', [], ['跌破止损位', '无条件执行']),
        ('核验三季报原文；首批28元，补仓26元，止损24元，止盈35元。',
         ['核验三季报原文。'], ['首批28元', '补仓26元']),
        ('核验新增订单，建议持有至明年中报。', ['核验新增订单。'], ['持有至明年中报']),
        # 公司历史价格与带主语的持仓历史是研究
        ('核对公司实际卖出价格：28元，跟踪订单。', ['核对公司实际卖出价格：28元，跟踪订单。'], []),
        ('该基金随后持有至年报披露。', ['该基金随后持有至年报披露。'], []),
        ('该基金解禁后清仓。', ['该基金解禁后清仓。'], []),
        ('该基金解禁后持有至年报披露。', ['该基金解禁后持有至年报披露。'], []),
        # 纯研究单句与同次终读重复句
        ('重要风险是新客户的存量订单集中在一家子公司。', ['重要风险是新客户的存量订单集中在一家子公司。'], []),
        ('总评分50.0分；建议持有。风险是毛利率回落。风险是毛利率回落。关注三季报披露。',
         ['风险是毛利率回落。', '关注三季报披露。'], ['总评分', '建议持有']),
        ('建议在毛利率企稳后观察新订单。', ['建议在毛利率企稳后观察新订单。'], []),
    ],
)
def test_final_read_keeps_research_and_drops_statements_and_directives(final_read, kept, dropped):
    """issue #114 复审（三轮）：终读是自然语言研究——只认整条子句就是该陈述的总评分
    /综合动作（由总分词与 _PLAN_ACTION_DESC 导出），明确执行指令只去掉指令区间与
    相连触发，其余句段保留；同次终读内重复句只保留一次。真实 build_view→Markdown。"""
    dims = _scored_six_dim(_all_default_dims())
    dims['signal'] = dims['signal'].model_copy(update={'one_sentence': _ONE_SENTENCE})
    md = render_markdown(build_view('样本', '300260', '2026-11-20', [], dims, [],
                                    final_conclusion=final_read))
    conclusion = _conclusion_part(md)
    for text in kept:
        assert conclusion.count(text) == 1, text
    for text in dropped:
        assert text not in md, text


@pytest.mark.parametrize('final_read', [
    # 总分陈述后接转折连词「但」：转折后的对抗事实保留，总分与区间标签不重复输出
    '总评分50分（中性震荡）但北美订单尚未验收。',
    '总评分50分但北美订单尚未验收。',
    # 复杂嵌套括注：外壳标签剥除，不吞中间证据与括注里的独立待核记号
    '总评分50分（中性震荡（抽样单据待获取）但北美订单尚未验收（待核））。',
])
def test_final_read_score_clauses_keep_adversarial_evidence(final_read):
    """第十一轮：总分/区间陈述的消耗边界延伸到转折连词「但/但是」，括注里被剥掉的
    只是陈述外壳（总分与区间标签），转折后的对抗事实、抽样证据与待核记号各保留
    一次。结论节范围断言（评分表固定输出「中性震荡」，不在全文查裸词）。"""
    dims = _scored_six_dim(_all_default_dims())
    dims['signal'] = dims['signal'].model_copy(update={'one_sentence': _ONE_SENTENCE})
    md = render_markdown(build_view('样本', '300260', '2026-11-20', [], dims, [],
                                    final_conclusion=final_read))
    conclusion = _conclusion_part(md)
    assert conclusion.count('北美订单尚未验收') == 1, conclusion
    assert all(text not in conclusion for text in ('中性震荡', '总评分50分')), conclusion
    # 复杂嵌套括注变体：中间证据与括注里的独立待核记号也各保留一次
    if '抽样单据待获取' in final_read:
        assert conclusion.count('抽样单据待获取') == 1 and conclusion.count('待核') == 1, conclusion


@pytest.mark.parametrize('final_read', [
    '总评分50分，单位毛利稳定。 单位毛利稳定；',
    '总评分50分，单位毛利稳定 。单位毛利稳定。',
])
def test_final_read_dedupe_ignores_edge_whitespace_and_terminal_punctuation(final_read):
    """同一规整的句子只出现一次：去两侧空白、忽略句末标点差异，不做相似度。"""
    dims = _scored_six_dim(_all_default_dims())
    md = render_markdown(build_view('样本', '300260', '2026-11-20', [], dims, [], final_conclusion=final_read))
    conclusion = _conclusion_part(md)
    assert conclusion.count('单位毛利稳定') == 1
    assert '总评分50分' not in md


@pytest.mark.parametrize('narrative_source', ['manager', 'signal'])
def test_final_read_dedupes_sentence_wise_against_displayed_content(narrative_source):
    """已展示的经理/信号叙事与终读同句只出现一次：按句比较（不是句对整段），共用
    同一个 seen 状态；叙事原段与独有核验照常保留。"""
    dims = _scored_six_dim(_all_default_dims())
    dims['signal'] = dims['signal'].model_copy(update={'one_sentence': _ONE_SENTENCE})
    narrative = '单位毛利稳定。订单交付仍未验收。'
    manager = {'section_narratives': {'investment': narrative}} if narrative_source == 'manager' else {}
    if narrative_source == 'signal':
        dims['signal'] = dims['signal'].model_copy(update={'narrative': narrative})
    md = render_markdown(build_view('样本', '300260', '2026-11-20', [], dims, [],
                                    final_conclusion='总评分50分，建议持有。单位毛利稳定。关注年报披露。',
                                    manager=manager))
    conclusion = _conclusion_part(md)
    assert narrative in conclusion  # 叙事原段保留
    assert conclusion.count('单位毛利稳定。') == 1
    assert '关注年报披露。' in conclusion and '总评分50分' not in md
