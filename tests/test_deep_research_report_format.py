"""Replay structured research through parsers and both report templates.
Run: python -m pytest tests/test_deep_research_report_format.py
No live model or provider calls; records use the observed production payload shape.
"""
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
    last_row = next(line for line in markdown.splitlines() if line.startswith('| 归母净利同比 |'))
    assert last_row + '\n\n' in markdown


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
    assert '正常16项' in md and '未完整完成2项' in md and '主动未选1项' in md
    business = split_dim_sections(md)['business']
    assert business.index('已取得主营产品收入') < business.index('模型请求超时')
    assert '[公司公告](https://example.com/report)' in business
    assert '尚未完整完成' in business
    assert '规则作战计划' in md and 'EV：**N/A' in md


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
    # 首屏唯一判断出口：信号一句话恰好一次；无综合判断节、无终读/概括/论点
    assert '核心逻辑：' + _ONE_SENTENCE in front
    assert md.count(_ONE_SENTENCE) == 1
    assert '## 综合判断' not in md and '总评分50.0分' not in md
    assert _EXEC_SUMMARY not in front and _INV_NARRATIVE not in front
    assert '■ **现金流平台。**' not in front and '核心论点' not in front
    # 引言块保留：数据截至/现价/综合评级/置信度/估值口径/章节完成状态
    assert '数据截至：2026-11-20' in front and '估值口径：**非估值分析' in front
    assert '评级：**' in front and '置信度：' in front and '本次章节：' in front
    # 结论节承载合格正文：叙事/概括/论点各恰好一次
    assert conclusion.count(_INV_NARRATIVE) == 1 and conclusion.count(_EXEC_SUMMARY) == 1
    assert '核心论点' in conclusion and md.count('■ **现金流平台。**') == 1
    # 评分表总分唯一展示（终读首句总分不再重印）
    assert md.count('加权总分') == 1 and '总评分' not in md
    score_section = md.split('## 五、评分表')[1].split('## 六、分项依据')[0]
    assert '**加权总分：50.0/100 —— 中性震荡**' in score_section
    assert md.count('区间标尺') == 1 and md.count('结算验证') == 1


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
    # 结论节仍结构完整：规则回退标题、操作表、评分表（plan 默认无有效点位，
    # issue #116 审查反例 3：买卖脚注与台账编号说明仅在有有效方案时展示）
    assert '规则作战计划' in conclusion and '📌 怎么读这张表' not in conclusion
    assert '台账编号' not in conclusion


def test_single_judgment_outlet_partial_report_note_once():
    """部分报告：依据不足说明全文恰好一次（首屏），结论节/评分表不重印；
    含总分的终读不渲染；局部评分适用范围只在评分表。"""
    dims = _scored_six_dim(_all_default_dims())
    dims['scenarios'] = dims['scenarios'].model_copy(update={
        'status': 'degraded', 'degraded_reason': '模型请求超时，未完成本维度研究',
    })
    md = render_markdown(build_view('样本', '300260', '2026-11-20', [], dims, [],
                                    final_conclusion=_FINAL))
    note = '财务估值或资金依据不完整，暂不形成综合目标价或操作建议'
    assert md.count(note) == 1
    front = md.split('## 一、结论')[0]
    conclusion = _conclusion_part(md)
    assert note in front and note not in conclusion
    assert '总评分50.0分' not in md and '## 综合判断' not in md
    assert md.count('可用维度评分') == 1 and md.count('仅作局部研究参考') == 1
    score_section = md.split('## 五、评分表')[1].split('## 六、分项依据')[0]
    assert '**可用维度评分 50.0/100，仅作局部研究参考，不形成完整投资判断。**' in score_section
    assert '—— 中性震荡' not in score_section
    assert '未完整完成1项' in md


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
    assert '市值：' in md and '未提供报告期' in md
    assert '最新披露期' not in md and '估值评价：' in md
    legacy = _valuation_snapshot(dim.model_copy(update={
        'valuation_detail': {**dim.valuation_detail, 'pe_ttm': 25.0},
    }))
    assert 'PE(TTM)：25.00 倍' in legacy and 'PB：' not in legacy


def test_valuation_snapshot_keeps_legacy_valuation_without_quality_readings():
    """无核验读数的旧载荷估值（data_quality 缺席）：PE/PB 独有数值保留在
    估值快照，零值按数值呈现，市值缺失披露保留，空估值不渲染。"""
    from src.deep_research_dims.render import _valuation_snapshot
    from src.schemas.deep_research_dims import FundamentalDim

    md = _valuation_snapshot(FundamentalDim().model_copy(update={
        'valuation_detail': {'pe_ttm': 0, 'pb': 0.0, 'market_cap': 0, 'assessment': '零值口径'},
    }))
    assert 'PE(TTM)：0.00 倍' in md and 'PB：0.00 倍' in md and '市值：0.00 亿元' in md
    assert '数据缺失' not in md and '估值评价：零值口径' in md
    gaps = _valuation_snapshot(FundamentalDim().model_copy(update={
        'valuation_detail': {'pe_ttm': None, 'pb': '缺失', 'market_cap': None},
    }))
    assert 'PE(TTM)' not in gaps and 'PB：' not in gaps
    assert '市值：数据缺失' in gaps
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
    front = md.split('## 一、结论')[0]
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

    def _builders(quote: dict):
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
    assert '现价：**不可用（实时行情未取得，历史收盘不冒充现价）**' in front
    assert '｜ 参考价差：' not in front  # 回退收盘不计算/渲染价差段
    assert '机构目标价综合值：**25.0 元**' in front  # 真实机构目标价保留
    assert '信号未完整完成（当前价格缺失或无效，无法计算参考价差）' in front
    # 历史行情证据保留：DataDim 叙述/统计中的收盘仍可见，规则对照行标非现价
    from src.deep_research_dims.render import _rule_plan_table
    from src.schemas.report_schema import SniperPoints, PositionStrategy
    dims['plan'] = dims['plan'].model_copy(update={
        'sniper_points': SniperPoints(ideal_buy=18.0, secondary_buy=17.0, stop_loss=16.0, take_profit=24.0),
        'position_strategy': PositionStrategy(suggested_position='观察', entry_plan='条件买入', risk_control='风控'),
    })
    table = _rule_plan_table(dims['plan'], data, signal, dims['conclusion'], False, historical_price_row=True)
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
    assert '现价：**不可用（实时行情未取得，历史收盘不冒充现价）**' in front_skip
    assert '｜ 参考价差：' not in front_skip
    assert '机构目标价综合值：**25.0 元**' in front_skip
    assert '置信度：不可用（未选信号）' in front_skip
    # 显式传真值形态：缺现价报告同一断言（orchestrator 传入路径的等价入口）
    dims_p = _all_default_dims()
    dims_p['data'], dims_p['scenarios'], dims_p['signal'] = data, scenarios, signal
    md_p = render_markdown(build_view('飞凯材料', '300398', '2026-12-03T15:00:00', [], dims_p, [],
                                      adopted_quote_price=None))
    assert '现价：**不可用（实时行情未取得，历史收盘不冒充现价）**' in md_p.split('## 一、结论')[0]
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
