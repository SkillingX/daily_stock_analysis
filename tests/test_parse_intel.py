# -*- coding: utf-8 -*-
"""情报解析与事件表格契约测试（issue #40；issue #68 语义收敛）。

合理长度的根因/事件/结果/核验动作正文不得被解析层静默硬截；
未来事件以表格呈现，结果与核验动作数量不等时不逐项配对。
issue #68：事件预案（plans）槽位只允许研究核验/跟踪动作，独立交易指令
（含 T1 买卖编号、仓位/止损类）在采用边界拒绝并披露，不进入缓存与派生证据。
"""

from __future__ import annotations

from typing import Any

import pytest

from src.agent.deep_research.orchestrator import _parse_intel
from src.deep_research_dims.render import _event_plans_view
from src.schemas.deep_research_dims import IntelDim


def _calendar_entry(
    event: str = "年度业绩预告",
    date: str = "2026-04-30",
    outcomes: Any = None,
    plans: Any = None,
) -> dict:
    return {
        "event": event,
        "date": date,
        "outcomes": ["超预期：全年净利上修"] if outcomes is None else outcomes,
        # issue #68：默认预案为研究核验/跟踪动作（合法形态）
        "plans": ["业绩预告披露后对照公告原文核验净利与毛利率阈值"] if plans is None else plans,
    }


def _intel(calendar: list[dict]) -> IntelDim:
    dim, _ = _parse_intel({"event_calendar": calendar}, 1)
    return dim


class TestParseIntelKeepsFullText:
    def test_root_cause_320_chars_not_truncated(self):
        text = "这是用于确认文本截断的完整句子。" * 20  # 320 字符
        dim, _ = _parse_intel(
            {"root_cause": {k: text for k in ("event", "mechanism", "magnitude", "persistence")}}, 1
        )
        assert dim.root_cause is not None
        assert dim.root_cause.event == text
        assert dim.root_cause.mechanism == text
        assert dim.root_cause.magnitude == text
        assert dim.root_cause.persistence == text

    def test_fifth_and_later_outcomes_plans_kept(self):
        outcomes = [f"第{i}种可能结果及其具体传导路径说明" for i in range(1, 7)]
        plans = [f"第{i}条核验动作：对照披露原文验证该结果的成立条件" for i in range(1, 7)]
        dim, _ = _parse_intel({"event_calendar": [_calendar_entry(outcomes=outcomes, plans=plans)]}, 1)
        assert len(dim.event_calendar[0].outcomes) == 6
        assert len(dim.event_calendar[0].plans) == 6

    def test_seventh_event_kept(self):
        calendar = [
            _calendar_entry(event=f"事件{i}", date="2026-05-01") for i in range(1, 8)
        ]
        dim, _ = _parse_intel({"event_calendar": calendar}, 1)
        assert len(dim.event_calendar) == 7

    def test_overflow_disclosed_in_truncation_notes(self):
        """审查反例：11 个事件、每项 9 个结果 → 丢弃数量随报告保存（truncation_notes）。"""
        calendar = [
            _calendar_entry(
                event=f"事件{i}",
                date="2026-05-01",
                outcomes=[f"结果{i}-{j}" for j in range(1, 10)],
                plans=[f"核验动作{i}-{j}" for j in range(1, 3)],
            )
            for i in range(1, 12)
        ]
        dim, _ = _parse_intel({"event_calendar": calendar}, 1)
        assert len(dim.event_calendar) == 10
        assert all(len(ev.outcomes) == 8 for ev in dim.event_calendar)
        notes = "；".join(dim.truncation_notes)
        assert "丢弃 1 项" in notes
        assert "可能结果超出 8 条上限，丢弃 1 条" in notes

    def test_extreme_length_truncation_disclosed(self):
        huge = "超" * 5000
        dim, _ = _parse_intel({"root_cause": {"event": huge}}, 1)
        assert dim.root_cause is not None
        assert len(dim.root_cause.event) < len(huge)
        assert "截断" in dim.root_cause.event

    def test_evidence_long_text_kept(self):
        evidence = "公告原文摘录：公司预计 2026 年前三季度实现归母净利润 12.3 亿元，" * 10
        dim, _ = _parse_intel(
            {"evidence_items": [{"evidence": evidence, "strength": "strong_positive", "lr": 2.0, "date": "2026-10-01"}]}, 1
        )
        assert dim.evidence_items and dim.evidence_items[0].evidence == evidence


class TestPlanDirectiveRejection:
    """issue #68：预案槽位的独立交易指令在采用边界拒绝并披露。"""

    def test_independent_trade_plans_rejected_and_disclosed(self):
        """冻结反例形态：T1 编号买入/仓位/止损指令不得进入采用载荷。"""
        dim = _intel(
            [
                _calendar_entry(
                    event="年度业绩预告",
                    outcomes=["净利超预期", "净利符合预期"],
                    plans=[
                        "T1-R 右侧确认买入：确认净利达标后于放量收复 36 元时建仓，仓位 ≤3%",
                        "T1-SL 止损：跌破 32 元无条件清仓离场（一票否决）",
                    ],
                )
            ]
        )
        assert dim.event_calendar[0].plans == []
        notes = "；".join(dim.truncation_notes)
        assert "未采用" in notes
        assert "研究核验/跟踪动作" in notes
        assert "规则作战计划" in notes
        # 被拒绝的指令数字不复制进任何采用字段
        assert "36 元" not in notes and "32 元" not in notes

    def test_plain_trade_word_plan_rejected(self):
        dim = _intel([_calendar_entry(plans=["回调加仓，跌破前低止损"])])
        assert dim.event_calendar[0].plans == []
        assert "未采用" in "；".join(dim.truncation_notes)

    @pytest.mark.parametrize(
        "entry, accepted",
        [
            ("评级为“买入300股”", False),
            ("评级为买入300股", False),
            ("评级为买入 300股", False),
            ("券商将历史评级下调至“卖出全部持仓”", False),
            ("核验券商历史评级由“持有”上调为“买入300股”", False),
            ("评级为“买入”", True),
            ("券商评级由“买入”降至“持有”", True),
            ("券商将历史评级下调至“卖出”", True),
            ("评级为买入，维持观察", True),
            ("评级为“买入”300股", False),
            ("评级为“卖出”全部持仓", False),
            ("评级为买入（300股）", False),
            ("评级为“买入”，仍需核对合同", True),
            ("评级为“买入”（维持评级）", True),
            ("评级为“买入”（2025年年报口径），继续核验", True),
            ("评级为“买入”（全部持仓），继续核验", False),
            # 括注按句段切段后任一段是已知操作参数即附属操作参数括注：第一段参数加
            # 其后的独立执行片段与「（全部持仓）」同样不豁免（R39 实际 producer 反例）
            ("评级为“卖出”（全部持仓，分两批）", False),
            ("评级为“买入”（300股，分两批）", False),
            # 槽后经已知并列/转折连词独立续接的子句是另一条语句：完整评级标签保留，
            # 连词之后若有独立执行动作（且立即卖出）遮蔽只盖标签、照常拒绝；
            # 连词之后首个分段仍是已知操作参数时槽没有闭合（连接词不能把操作参数
            # 转成独立事实）
            ("券商评级为“买入”且维持原目标价", True),
            ("券商评级为“买入”并维持原目标价", True),
            ("券商评级为买入且维持原目标价", True),
            ("券商评级为“买入”但下调目标价", True),
            ("券商评级为“买入”，且维持原目标价", True),
            ("评级为“买入”且立即卖出", False),
            ("评级为“卖出”并分两批", False),
            ("评级为“卖出”且只按收盘价", False),
            ("评级为“卖出”，只按收盘价", False),
            ("评级为“卖出”但只按收盘价", False),
            ("评级为“卖出”但是分两批", False),
            ("评级为“卖出”，全部持仓，分两批", False),
            ("评级为“卖出”（全部持仓并分两批）", False),
            # 真句界之后的文字是新语句：独立价格事实不附着到前一句的评级槽
            ("券商评级为“买入”。20元，是去年四季度的高点。", True),
            # 括注是封闭单元：采用判定遍历括注内全部分段（内部句读不截断）——后段出现
            # 已知操作参数即附属操作参数括注、槽不豁免；整段无参数的口径括注不破坏豁免
            ("评级为“卖出”（北美订单尚未验收。全部持仓，分两批。）", False),
            ("评级为“卖出”（截至昨晚。理由见券商研报。）", True),
        ],
    )
    def test_rating_slot_boundary_on_both_columns(self, entry, accepted):
        """完整评级槽右边界（终读与情报结构化同一遮蔽助手）：槽体整体是一个评级标签才
        豁免——数量/持仓文字与指令操作数不豁免，裸标签跳过空白后须是分隔、结束、迁移
        连词或经已知并列/转折连词独立续接的另一条子句（分隔标点或连接词之后首个分段
        仍是已知操作参数时槽没有闭合——边界字符不能把操作参数转成独立事实）；干净评级槽
        在 plans 与 outcomes 两列照常采纳，同槽位的独立研究条目不受影响。"""
        dim = _intel([_calendar_entry(
            outcomes=[entry, "观察实际交付"], plans=[entry, "核对合同原文"],
        )])
        event = dim.event_calendar[0]
        assert (entry in event.plans) == accepted, (entry, event.plans)
        assert (entry in event.outcomes) == accepted, (entry, event.outcomes)
        assert "核对合同原文" in event.plans and "观察实际交付" in event.outcomes

    def test_shared_directive_guard_on_plans_keeps_rating_citations(self):
        """第九轮：预案槽位在原词表之外复用经理模块的明确执行指令判断（同一份评级引用/
        研究术语遮蔽）：「核对公告（立即退出）」「站稳28元立即退出」拒绝并披露，
        「核对机构原文（买入（评级））」与跨主体价格核验保留。"""
        dim = _intel([
            _calendar_entry(plans=[
                "核对机构原文（买入（评级））",
                "核对公告（立即退出）",
                "站稳28元立即退出",
                "核验股价跌破20元后基金是否退出前十大股东",
                "核验基金解禁后持有至2026年 年报披露",
                "核验该基金是否于限售解禁后持有至年报披露",
                "核验订单后持有至年报",
            ]),
            # 第十一轮：主体只修饰核验材料（基金公告/机构研报/管理层订单/增持公告）时，
            # 余下的持有仍是读者指令；主体自身行为（解禁）才是客观事实核验
            _calendar_entry(plans=[
                "核验基金公告后持有至年报",
                "核对机构研报后持有至年报",
                "核验公司管理层披露的订单后持有至年报",
                "核验基金披露后建议持有至年报",
                "核验大股东增持公告后继续持有至年报",
                "核验机构订单后持有至年报",
            ]),
            # 第十一轮复审：明确读者指令优先于事实判断，判断只绑定持有之前的核验
            # 前置段——「解禁后建议/投资者应」是指令，行为修饰材料（解禁后发布的
            # 公告）或出现在期限里同样是指令；「是否」修饰第三方行为不限字数走事实
            _calendar_entry(plans=[
                "核验基金解禁后建议持有至年报",
                "核验公告后建议持有至基金解禁后披露",
                "核验基金解禁后投资者应持有至年报披露",
                "核验基金解禁后发布的公告后继续持有至年报披露",
                "核验该基金是否在限制期满后仍持有至年报披露",
                "核验该基金是否在法定限售股份正式解禁后持有至年报披露",
            ]),
            # 第十二轮：主语锚定与「应当/仍」——材料开头、「的公告」截断主谓是
            # 指令；真主语「在」时间结构直达持有属事实；「应当」与建议同判、「仍」
            # 只作事实承接标志
            _calendar_entry(plans=[
                "核验公告中基金是否解禁的描述后继续持有至年报披露",
                "核验该基金是否已解禁的公告后继续持有至年报",
                "核验该基金在锁定期结束后仍持有至年报披露",
                "核验基金解禁后应当持有至年报",
                "核验基金解禁后仍持有至年报",
            ]),
            # 第十三轮：最后一个「后」与持有之间的整段引导词是修饰词叠加明确祈使
            # （仍应/仍建议/就应当）才是指令，「仍」单独是事实承接；材料只认已知尾名
            # （的公告/描述/研报），「公司的锁定期结束后」不截断主谓；「大股东」是直接主体
            _calendar_entry(plans=[
                "核验基金解禁后仍应持有至年报",
                "核验基金解禁后仍建议持有至年报",
                "核验基金解禁后就应当持有至年报",
                "核验该基金是否在公司的锁定期结束后持有至年报披露",
                "核验大股东在锁定期结束后仍持有至年报披露",
                # 第二十轮：普通日期读完整年月日、去年接月日；发布方前的完整日期不必带
                # 「由」；显式祈使优先
                "核验该基金在2025年3月15日公司发布的回购公告后仍持有至年报披露",
                "核验该基金在公司去年12月15日发布的回购公告后仍持有至年报披露",
                "核验该基金在公司2025年3月15日发布的回购公告后仍应持有至年报披露",
            ]),
            # 第十四轮：显式「投资者宜/需/要/可」与「投资者应」同判，裸「宜」不扩大；
            # 最后一个「后」之前以已知材料尾名收尾（「最新公告」）是材料
            _calendar_entry(plans=[
                "核验基金解禁后投资者宜持有至年报",
                "核验基金解禁后投资者需持有至年报",
                "核验基金解禁后投资者要持有至年报",
                "核验基金解禁后投资者可持有至年报",
                "核验该基金是否已解禁的最新公告后继续持有至年报",
                "核验基金解禁后宜持有至年报",
                "核验基金解禁后投资者仍持有至年报披露",
            ]),
            # 第十五轮：引导词「随后」自身含「后」不截断判定；明确主体的「在/于」
            # 时间从句（材料名作时间锚）是事实
            _calendar_entry(plans=[
                "核验该基金是否已解禁的公告后随后继续持有至年报",
                "核验该基金是否已解禁的最新公告后随后继续持有至年报",
                "核验基金是否已解禁后投资者宜随后持有至年报",
                "核验该基金是否在公司发布回购公告后持有至年报披露",
                "核验基金解禁后随后持有至年报披露",
                # 第十九轮：材料名里的动词（预披露公告）不是另一个定语标记；外层真实
                # 独立发布方（公司、其他基金）保留
                "核验该基金在去年发布的预披露公告后继续持有至年报",
                "核验该基金在该基金发布的增持公告后由公司披露的回购公告后仍持有至年报披露",
                "核验该基金在公司发布的回购公告后由其他基金披露的增持公告后仍持有至年报披露",
            ]),
            # 「在/于」时间结构成对区分：出材料动词加「的」引出材料（主体修饰核验
            # 材料）是指令；「公司发布最新的回购公告」是时间事件，是否/非是否两形都保留
            _calendar_entry(plans=[
                "核验该基金在限售期结束后发布的增持公告后继续持有至年报",
                "核验该基金在去年发布的公告后继续持有至年报",
                "核验该基金是否在公司发布最新的回购公告后持有至年报披露",
                "核验该基金在公司发布最新的回购公告后仍持有至年报披露",
                # 第十九轮：内层时间参照里的发布者不算最终材料的发布者
                "核验该基金在公司发布的回购公告后由该基金披露的增持公告后继续持有至年报",
                # 第二十轮：完整年月日与 ISO 日期；同一主体在明确日期发布材料后继续持有仍拒绝
                "核验该基金在公司2025年3月15日发布的回购公告后仍持有至年报披露",
                "核验该基金在公司2025-03-15发布的回购公告后仍持有至年报披露",
                "核验该基金在2025年3月15日由该基金披露的增持公告后继续持有至年报",
            ]),
            # 第十七轮：出材料动词可带体标记；材料由独立发布方（公司）出具时是主体
            # 何时持有的时间参照，有无「是否」都保留；明确祈使与投资者引导仍优先
            _calendar_entry(plans=[
                "核验该基金在去年披露过的增持公告后随后继续持有至年报",
                "核验该基金在去年披露过的增持公告后仍应持有至年报",
                "核验该基金是否在公司发布的回购公告后投资者需随后持有至年报",
                "核验该基金是否在公司发布的回购公告后仍持有至下一次年报披露",
                "核验该基金在公司发布的回购公告后仍持有至年报披露",
                "核验该基金是否已在公司发布最新的回购公告后持有至年报披露",
                # 第十九轮：发布方前可有普通时间词（不必带「由」）；年月连续的日期
                "核验该基金在去年公司发布的回购公告后仍持有至年报披露",
                "核验该基金在公司2025年3月发布的回购公告后仍持有至年报披露",
            ]),
            # 第十七轮后续：「已」可独立出现；发布者就是主体本身、或只是日期修饰与角色
            # 短语里的机构字面时不算独立发布方；带「其他」限定的同类发布者明确不同
            _calendar_entry(plans=[
                "核验该基金已在去年发布的公告后继续持有至年报",
                "核验该基金在去年由该基金披露过的增持公告后随后继续持有至年报",
                "核验该基金在股东大会后发布的公告后继续持有至年报",
                "核验该基金在作为公司股东披露过的增持公告后继续持有至年报",
                "核验该基金已在公司发布的回购公告后仍持有至年报披露",
                "核验该基金在公司去年披露过的回购公告后仍持有至年报披露",
                "核验该基金在其他基金披露过的公告后仍持有至年报",
                "核验该基金在其他股东披露过的公告后仍持有至年报",
            ]),
        ])
        # 评级引用、跨主体价格核验、第三方行为的客观事实核验保留；括注祈使、触发动作、
        # 读者自己的前置核验后持有指令、材料修饰主体的持有指令拒绝
        assert dim.event_calendar[0].plans == [
            "核对机构原文（买入（评级））", "核验股价跌破20元后基金是否退出前十大股东",
            "核验基金解禁后持有至2026年 年报披露", "核验该基金是否于限售解禁后持有至年报披露",
        ]
        assert dim.event_calendar[1].plans == []
        assert dim.event_calendar[2].plans == [
            "核验该基金是否在限制期满后仍持有至年报披露",
            "核验该基金是否在法定限售股份正式解禁后持有至年报披露",
        ]
        assert dim.event_calendar[3].plans == [
            "核验该基金在锁定期结束后仍持有至年报披露", "核验基金解禁后仍持有至年报",
        ]
        assert dim.event_calendar[4].plans == [
            "核验该基金是否在公司的锁定期结束后持有至年报披露",
            "核验大股东在锁定期结束后仍持有至年报披露",
            "核验该基金在2025年3月15日公司发布的回购公告后仍持有至年报披露",
            "核验该基金在公司去年12月15日发布的回购公告后仍持有至年报披露",
        ]
        assert dim.event_calendar[5].plans == [
            "核验基金解禁后宜持有至年报", "核验基金解禁后投资者仍持有至年报披露",
        ]
        assert dim.event_calendar[6].plans == [
            "核验该基金是否在公司发布回购公告后持有至年报披露", "核验基金解禁后随后持有至年报披露",
            "核验该基金在该基金发布的增持公告后由公司披露的回购公告后仍持有至年报披露",
            "核验该基金在公司发布的回购公告后由其他基金披露的增持公告后仍持有至年报披露",
        ]
        assert dim.event_calendar[7].plans == [
            "核验该基金是否在公司发布最新的回购公告后持有至年报披露",
            "核验该基金在公司发布最新的回购公告后仍持有至年报披露",
            "核验该基金在公司2025年3月15日发布的回购公告后仍持有至年报披露",
            "核验该基金在公司2025-03-15发布的回购公告后仍持有至年报披露",
        ]
        assert dim.event_calendar[8].plans == [
            "核验该基金是否在公司发布的回购公告后仍持有至下一次年报披露",
            "核验该基金在公司发布的回购公告后仍持有至年报披露",
            "核验该基金是否已在公司发布最新的回购公告后持有至年报披露",
            "核验该基金在去年公司发布的回购公告后仍持有至年报披露",
            "核验该基金在公司2025年3月发布的回购公告后仍持有至年报披露",
        ]
        assert dim.event_calendar[9].plans == [
            "核验该基金已在公司发布的回购公告后仍持有至年报披露",
            "核验该基金在公司去年披露过的回购公告后仍持有至年报披露",
            "核验该基金在其他基金披露过的公告后仍持有至年报",
            "核验该基金在其他股东披露过的公告后仍持有至年报",
        ]
        assert sum("执行指令" in note for note in dim.truncation_notes) == 40

    def test_contextual_directive_rejected_in_both_event_columns(self):
        """第十七轮：同一操作放进可能结果列与放进预案列同一判定——预案与结果共用
        上下文执行指令检查，「核验订单后持有至年报」类指令不再因放进结果列而显示；
        两列各自的采用/拒绝披露保留，真实财务事实与研报评级引用照常呈现。"""
        instruction = "核验该基金在去年发布的公告后随后继续持有至年报"
        cashflow, rating = "经营现金流较上年增长17%", "券商维持“买入”评级"
        dim = _intel([_calendar_entry(outcomes=[instruction, cashflow, rating], plans=[instruction])])
        assert dim.event_calendar[0].outcomes == [cashflow, rating]
        assert dim.event_calendar[0].plans == []
        notes = "；".join(dim.truncation_notes)
        assert "第 1 条预案含独立交易指令（命中「执行指令」）" in notes
        assert "第 1 条可能结果含独立交易指令（命中「执行指令」）" in notes
        # 真实事件表：指令不出现在任何一列，事实结果与评级引用保留
        markdown = TestEventTableInMarkdown()._render([
            _calendar_entry(outcomes=[instruction, cashflow, rating], plans=[instruction])
        ])
        row = next(line for line in markdown.splitlines() if "年度业绩预告" in line)
        cells = row.split("|")
        assert instruction not in markdown
        assert cashflow in cells[3] and rating in cells[3] and cells[4].strip() == "—"

    def test_research_followup_plans_kept(self):
        """合规研究核验/跟踪动作与财务阈值条件保留。"""
        plans = [
            "披露后对照公告原文核验净利 ≥5.5 亿元且毛利率 ≥40% 的阈值",
            "跟踪原料价格披露并复核涨价假设，操作条件以本报告规则作战计划为准",
        ]
        dim = _intel([_calendar_entry(plans=list(plans))])
        assert dim.event_calendar[0].plans == plans
        assert dim.truncation_notes == []

    def test_outcomes_and_evidence_free_text_not_touched(self):
        """事件/结果/证据属自由叙述：合法研报引用（增持/目标价）不得被无差别删除。"""
        dim, _ = _parse_intel(
            {
                "event_calendar": [
                    _calendar_entry(
                        outcomes=["券商维持增持评级且目标价 29.4 元获得市场认可", "目标价下调至现价下方"],
                        plans=["对照研报原文核验目标价依据"],
                    )
                ],
                "evidence_items": [
                    {"evidence": "华泰证券维持增持评级，目标价 29.4 元（news 级二手）", "strength": "weak_positive", "lr": 1.2, "date": "2026-10-30"}
                ],
            },
            1,
        )
        assert "增持评级" in dim.event_calendar[0].outcomes[0]
        assert dim.event_calendar[0].plans == ["对照研报原文核验目标价依据"]
        assert "增持" in dim.evidence_items[0].evidence
        assert dim.truncation_notes == []

    def test_mixed_plans_keep_compliant_and_reject_directive(self):
        dim = _intel(
            [
                _calendar_entry(
                    outcomes=["投产落地", "投产延期"],
                    plans=["公告确认投产后核验客户认证进展", "跌势结束后的 ≤2% 试探建仓", "跟踪产能利用率披露"],
                )
            ]
        )
        assert dim.event_calendar[0].plans == [
            "公告确认投产后核验客户认证进展",
            "跟踪产能利用率披露",
        ]
        notes = "；".join(dim.truncation_notes)
        assert "第 2 条预案含独立交易指令" in notes

    def test_rejection_count_matches_position_not_index(self):
        """披露中的条目序号按原始位置计，拒绝多条时各自可见。"""
        dim = _intel(
            [
                _calendar_entry(
                    outcomes=["A", "B", "C"],
                    plans=["核验一", "止损离场", "核验二", "36 元挂单买入"],
                )
            ]
        )
        notes = "；".join(dim.truncation_notes)
        assert "第 2 条预案" in notes and "第 4 条预案" in notes
        assert len(dim.event_calendar[0].plans) == 2

    def test_quoted_rating_reference_is_research_followup(self):
        """root 反例：引号内评级引用（维持“买入”评级）是合规核验动作。"""
        quoted = "核验券商维持“买入”评级、目标价29.4元的研报原文"
        dim = _intel([_calendar_entry(plans=[quoted])])
        assert dim.event_calendar[0].plans == [quoted]
        assert dim.truncation_notes == []

    def test_research_prefix_does_not_excuse_independent_trade(self):
        """root 反例：「核验」/「若…则」前缀不豁免独立交易指令。"""
        dim = _intel(
            [
                _calendar_entry(
                    plans=["核验财报后在36元买入，仓位3%", "若业绩超预期则增持至3%"]
                )
            ]
        )
        assert dim.event_calendar[0].plans == []
        notes = "；".join(dim.truncation_notes)
        assert notes.count("未采用") == 2

    def test_quoted_number_directive_not_excused(self):
        """root 反例：引号包裹数字指令（执行“36元买入、仓位3%”）不豁免。"""
        dim = _intel([_calendar_entry(plans=["若超预期，执行“36元买入、仓位3%”"])])
        assert dim.event_calendar[0].plans == []
        assert "未采用" in "；".join(dim.truncation_notes)

    def test_quoted_non_rating_command_not_excused_even_without_numbers(self):
        """协调者简洁性决定：引号内非评级交易命令（无数字）同样拒绝。"""
        dim = _intel([_calendar_entry(plans=["若兑现不及预期，执行“止损离场”"])])
        assert dim.event_calendar[0].plans == []
        assert "未采用" in "；".join(dim.truncation_notes)

    def test_bare_rating_quote_without_context_not_excused(self):
        """root 反例：引号内容是评级标签但无评级语境（则“买入”）仍是指令。"""
        dim = _intel([_calendar_entry(plans=["若业绩超预期则“买入”"])])
        assert dim.event_calendar[0].plans == []
        assert "未采用" in "；".join(dim.truncation_notes)

    def test_rating_quote_exception_requires_adjacent_context(self):
        """例外仅在紧邻评级语境生效：维持“买入”评级保留，脱离语境拒绝。"""
        kept = "核验券商维持“买入”评级、目标价29.4元的研报原文"
        dim = _intel(
            [
                _calendar_entry(
                    outcomes=["评级维持", "评级下调"],
                    plans=[kept, "若业绩超预期则“买入”"],
                )
            ]
        )
        assert dim.event_calendar[0].plans == [kept]
        notes = "；".join(dim.truncation_notes)
        assert "第 2 条预案含独立交易指令" in notes

    def test_rating_citation_independent_of_quote_punctuation(self):
        """spec 反例：无引号/ASCII 引号/弯引号评级引用语义一致，均保留。"""
        variants = [
            "核验券商维持买入评级、目标价29.4元的研报原文",
            '核验券商维持"买入"评级、目标价29.4元的研报原文',
            "核验券商维持“买入”评级、目标价29.4元的研报原文",
        ]
        for plan in variants:
            dim = _intel([_calendar_entry(plans=[plan])])
            assert dim.event_calendar[0].plans == [plan], plan
            assert dim.truncation_notes == [], plan

    def test_ascii_quotes_do_not_excuse_commands_or_bare_labels(self):
        """spec 反例：ASCII 引号不豁免指令（执行"36元买入、仓位3%"）与
        无评级语境的裸标签（若业绩超预期则"买入"）。"""
        kept = '核验券商维持"买入"评级、目标价29.4元的研报原文'
        dim = _intel(
            [
                _calendar_entry(
                    plans=[kept, '执行"36元买入、仓位3%"', '若业绩超预期则"买入"']
                )
            ]
        )
        assert dim.event_calendar[0].plans == [kept]
        notes = "；".join(dim.truncation_notes)
        assert notes.count("未采用") == 2

    def test_unquoted_rating_evidence_survives_to_bayesian(self):
        """standards 反例：无引号「券商维持买入评级，目标价29.4元」证据
        在贝叶斯消费前不被删除。"""
        evidence = "券商维持买入评级，目标价29.4元（news级二手）"
        dim, _ = _parse_intel(
            {
                "evidence_items": [
                    {"evidence": evidence, "strength": "weak_positive", "lr": 1.2, "date": "2026-10-30"}
                ]
            },
            1,
        )
        assert [item.evidence for item in dim.evidence_items] == [evidence]
        assert dim.truncation_notes == []

    def test_rating_citation_does_not_excuse_directive_elsewhere(self):
        """豁免只覆盖紧邻评级语境的标签本身；同一条目其他位置的指令仍拒绝。"""
        dim = _intel(
            [_calendar_entry(plans=["核验维持买入评级研报，然后在36元买入、仓位3%"])]
        )
        assert dim.event_calendar[0].plans == []
        assert "未采用" in "；".join(dim.truncation_notes)

    def test_quoted_factual_spans_still_preserved(self):
        """引号内事实性短语（非评级标签、非指令）不受影响。"""
        plans = ["预告披露后复核“业绩兑现—估值扩张”链条是否延续", "跟踪“部分产品价格上涨”的持续性披露"]
        dim = _intel([_calendar_entry(plans=list(plans))])
        assert dim.event_calendar[0].plans == plans

    def test_shareholder_increase_tracking_preserved(self):
        """root 反例：「核对股东增持公告」是股东行为跟踪，不是交易指令。"""
        plans = ["核对股东增持公告", "核验券商维持增持评级、目标价29.4元的研报原文"]
        dim = _intel([_calendar_entry(plans=list(plans))])
        assert dim.event_calendar[0].plans == plans

    def test_cross_subject_price_verification_kept_adjacent_execution_rejected(self):
        """#115 复审：报价触发守卫不吃跨主体文本——「跌破20元后…是否退出…名单」
        是合法核验（保留）；连接词/标点组合紧邻执行动作（后立即/，立即/就）仍
        拒绝。"""
        kept = "核验股价跌破20元后基金是否退出前十大股东"
        dim = _intel(
            [
                _calendar_entry(
                    plans=[
                        kept,
                        "股价跌破20元后立即退出",
                        "跌破20元，立即退出",
                        "跌破20元就退出",
                        "回落至15元，清仓",
                    ]
                )
            ]
        )
        assert dim.event_calendar[0].plans == [kept]
        notes = "；".join(dim.truncation_notes)
        assert notes.count("未采用") == 4

    def test_directive_in_outcomes_rejected_not_adopted(self):
        """root 反例：outcomes 夹带「36元买入、仓位3%」不进入采用载荷。"""
        trade = "业绩超预期后36元买入，仓位3%"
        dim = _intel(
            [
                _calendar_entry(
                    outcomes=[trade, "净利润5.5亿元"],
                    plans=["核验公告原文"],
                )
            ]
        )
        assert trade not in dim.event_calendar[0].outcomes
        assert dim.event_calendar[0].outcomes == ["净利润5.5亿元"]
        assert any("可能结果含独立交易指令" in note for note in dim.truncation_notes)

    def test_directive_in_evidence_rejected_before_bayesian(self):
        """root 反例：evidence_items 夹带指令在贝叶斯消费前拒绝并披露。"""
        trade = "业绩超预期后36元买入，仓位3%"
        dim, _ = _parse_intel(
            {
                "event_calendar": [_calendar_entry(plans=["核验公告原文"])],
                "evidence_items": [
                    {"evidence": trade, "strength": "weak_positive", "lr": 1.3, "date": "2026-10-30"},
                    {"evidence": "券商维持增持评级，目标价29.4元（news 级二手）", "strength": "weak_positive", "lr": 1.2, "date": "2026-10-30"},
                ],
            },
            1,
        )
        assert [e.evidence for e in dim.evidence_items] == [
            "券商维持增持评级，目标价29.4元（news 级二手）"
        ]
        assert any("不进入贝叶斯证据链" in note for note in dim.truncation_notes)

    def test_directive_in_event_title_rejects_whole_event(self):
        """root 反例：事件标题夹带指令时整个事件不采用，不清洗标题伪装合规。"""
        bad_event = "业绩超预期后36元买入，仓位3%"
        dim = _intel(
            [
                {"event": bad_event, "date": "未知", "outcomes": ["净利润5.5亿元"], "plans": ["核验公告原文"]},
                _calendar_entry(event="年度业绩预告"),
            ]
        )
        assert [ev.event for ev in dim.event_calendar] == ["年度业绩预告"]
        assert any("标题含独立交易指令" in note for note in dim.truncation_notes)

    def test_legitimate_event_titles_preserved(self):
        """披露/解禁/会议等合法事件标题不受指令检测影响。"""
        titles = [
            "2026 年度业绩预告 / 年报预约披露（净利润同比变动超 50% 触发预告披露）",
            "控股股东股份变动与监管合规事件（历史处罚记录存在，新增检索为空属数据缺失）",
        ]
        dim = _intel([_calendar_entry(event=title) for title in titles])
        assert [ev.event[:12] for ev in dim.event_calendar] == [title[:12] for title in titles]
        assert dim.truncation_notes == []

    def test_gr11_requires_followup_only_when_completely_missing(self):
        """GR11 语义对齐：核验动作少于结果数是正常形态，缺失才提示。"""
        dim = _intel(
            [_calendar_entry(outcomes=["A", "B", "C"], plans=["核验公告原文"])]
        )
        payload = dim.model_dump()
        from src.deep_research_dims.guardrail import rule11_event_plan_completeness

        assert rule11_event_plan_completeness(payload) == []
        empty = _intel(
            [_calendar_entry(outcomes=["A", "B"], plans=[])]
        )
        events = rule11_event_plan_completeness(empty.model_dump())
        assert len(events) == 1
        assert "无研究核验/跟踪动作" in events[0].reason


class TestSlotShapeNormalization:
    """issue #68 真实报告反例（2026-10-30 飞凯材料授权实跑证据）：
    outcomes/plans 槽位以单个完整字符串返回，旧实现按字符拆成条目并伪造
    「超出 8 条上限，丢弃 33 条」披露。归一化契约：单个字符串是一条完整
    条目；字符串数组保持原序与既有上限语义；缺失/空一致；错误容器/标量
    与非字符串成员可见拒绝——不清洗成研究内容、不静默消失、不拖垮整个研究。
    """

    # 2026-10-30 飞凯材料真实响应中的完整 plans 字符串（按事件顺序）
    _OBSERVED_STRING_PLANS = [
        "对照巨潮资讯公告原文核验预告中的营收/净利润区间与变动原因，并与三季报趋势交叉验证",
        "跟踪披露后逐项核验分业务收入、毛利率、一次性损益明细（以定期报告原文为准）",
        "跟踪公司公告及投资者关系活动记录（primary）确认量产时点与产能数据；核验此前试生产报道的真实性",
        "跟踪行业协会/权威产业报告及监管公告，量化对光通信涂料/半导体材料订单的影响",
    ]

    def test_observed_single_string_plans_kept_whole(self):
        """真实响应重放：四个事件的 plans 均为单个完整字符串，各自完整保留为
        一条，不按字符拆散，也不伪造超限丢弃披露。"""
        calendar = [
            _calendar_entry(event=f"事件{i}", outcomes=[f"结果{i}"], plans=plan)
            for i, plan in enumerate(self._OBSERVED_STRING_PLANS, 1)
        ]
        dim, _ = _parse_intel({"event_calendar": calendar}, 1)
        assert [ev.plans for ev in dim.event_calendar] == [
            [plan] for plan in self._OBSERVED_STRING_PLANS
        ]
        assert dim.truncation_notes == []

    def test_observed_outcomes_list_and_string_plans_coexist(self):
        """真实报告形态：outcomes 为正常字符串数组、plans 为单字符串，二者并存。"""
        dim = _intel(
            [
                _calendar_entry(
                    event="2026 年年度业绩预告或快报",
                    date="未知（通常次年 1 月底前）",
                    outcomes=[
                        "净利润同比大幅增长（半导体/光通信材料需求放量）",
                        "净利润同比小幅增长或持平",
                        "净利润同比下滑",
                    ],
                    plans=self._OBSERVED_STRING_PLANS[0],
                )
            ]
        )
        assert len(dim.event_calendar[0].outcomes) == 3
        assert dim.event_calendar[0].plans == [self._OBSERVED_STRING_PLANS[0]]
        assert dim.truncation_notes == []

    def test_single_string_outcome_kept_whole(self):
        observed = "净利润同比大幅增长（半导体/光通信材料需求放量）"
        dim = _intel([_calendar_entry(outcomes=observed)])
        assert dim.event_calendar[0].outcomes == [observed]
        assert dim.truncation_notes == []

    def test_missing_none_and_empty_slots_consistent(self):
        # 键完全缺失与显式 null、空字符串一致为空
        dim, _ = _parse_intel(
            {"event_calendar": [{"event": "年度业绩预告", "date": "2026-04-30"}]}, 1
        )
        assert dim.event_calendar[0].outcomes == []
        assert dim.event_calendar[0].plans == []
        dim, _ = _parse_intel(
            {"event_calendar": [
                {"event": "年度业绩预告", "date": "2026-04-30", "outcomes": None, "plans": None}
            ]}, 1
        )
        assert dim.event_calendar[0].outcomes == []
        assert dim.event_calendar[0].plans == []
        dim = _intel([_calendar_entry(outcomes="", plans="")])
        assert dim.event_calendar[0].outcomes == []
        assert dim.event_calendar[0].plans == []
        assert dim.truncation_notes == []

    def test_single_string_trade_directive_rejected_whole(self):
        """字符串形态的独立交易指令整条拒绝并披露；不得按字符拆散后逐字绕过。"""
        directive = "T1-SL 止损：跌破 32 元无条件清仓离场（一票否决）"
        dim = _intel([_calendar_entry(plans=directive)])
        assert dim.event_calendar[0].plans == []
        notes = "；".join(dim.truncation_notes)
        assert "第 1 条预案含独立交易指令" in notes
        assert "未采用" in notes

    def test_string_outcome_trade_directive_rejected_whole(self):
        directive = "业绩超预期后36元买入，仓位3%"
        dim = _intel([_calendar_entry(outcomes=directive)])
        assert dim.event_calendar[0].outcomes == []
        assert "第 1 条可能结果含独立交易指令" in "；".join(dim.truncation_notes)

    @pytest.mark.parametrize("bad", [{"0": "核验公告原文"}, 123, 3.14, True])
    def test_wrong_container_or_scalar_rejected_visibly(self, bad):
        dim = _intel([_calendar_entry(plans=bad, outcomes=bad)])
        assert dim.event_calendar[0].plans == []
        assert dim.event_calendar[0].outcomes == []
        notes = "；".join(dim.truncation_notes)
        assert f"字段不是字符串或字符串数组（{type(bad).__name__}），未采用" in notes
        # 错误形状不得被 str() 清洗成研究内容
        assert str(bad) not in notes

    def test_non_string_list_members_rejected_positions_preserved(self):
        dim = _intel(
            [
                _calendar_entry(
                    outcomes=["事实结果一", 123, None, {"x": 1}, "事实结果二"],
                    plans=["核验公告原文", ["嵌套"], "核验跟踪数据披露"],
                )
            ]
        )
        assert dim.event_calendar[0].outcomes == ["事实结果一", "事实结果二"]
        assert dim.event_calendar[0].plans == ["核验公告原文", "核验跟踪数据披露"]
        notes = "；".join(dim.truncation_notes)
        assert "第 2 条可能结果非字符串（int），未采用" in notes
        assert "第 3 条可能结果非字符串（NoneType），未采用" in notes
        assert "第 4 条可能结果非字符串（dict），未采用" in notes
        assert "第 2 条应对预案非字符串（list），未采用" in notes
        adopted = dim.event_calendar[0].outcomes + dim.event_calendar[0].plans
        assert all("123" not in item and "None" not in item for item in adopted)

    def test_string_is_one_item_not_overflow_characters(self):
        """单字符串是 1 条：不伪造超限；真实 9 条列表仍正确丢弃并披露。"""
        long_plan = "对照披露原文逐项核验营收、净利润与毛利率区间及变动原因；" * 3
        dim = _intel([_calendar_entry(plans=long_plan)])
        assert len(dim.event_calendar[0].plans) == 1
        assert not any("上限" in note for note in dim.truncation_notes)
        nine = [f"核验动作{j}" for j in range(1, 10)]
        dim = _intel([_calendar_entry(plans=nine)])
        assert len(dim.event_calendar[0].plans) == 8
        assert "应对预案超出 8 条上限，丢弃 1 条" in "；".join(dim.truncation_notes)

    def test_mixed_string_list_keeps_order_and_rejects_directive(self):
        """真实数组形态与单字符串形态混合时：顺序保留，指令整条拒绝。"""
        plans = [
            "核验披露原文",
            "若业绩超预期则“买入”",
            self._OBSERVED_STRING_PLANS[1],
        ]
        dim = _intel([_calendar_entry(plans=list(plans))])
        assert dim.event_calendar[0].plans == [plans[0], plans[2]]
        notes = "；".join(dim.truncation_notes)
        assert "第 2 条预案含独立交易指令" in notes


class TestEventPlansTableView:
    def test_cell_pipe_and_newline_escaped(self):
        dim = _intel(
            [_calendar_entry(event="股权激励|授予", outcomes=["结果A\n带换行"], plans=["核验|含竖线"])]
        )
        view = _event_plans_view(dim)[0]
        assert len(view) == 1
        row = view[0]
        assert "|" not in row["event"].replace("\\|", "")
        assert "\\|" in row["event"]
        assert "\n" not in row["outcomes_md"]
        assert "\\|" in row["plans_md"]

    def test_unequal_outcomes_plans_not_paired(self):
        dim = _intel(
            [_calendar_entry(outcomes=["结果甲", "结果乙"], plans=["唯一核验动作"])]
        )
        rows = _event_plans_view(dim)[0]
        row = rows[0]
        # 两个结果、一个核验动作：各自独立编号，不按 1:1 配对
        assert row["outcomes_md"].count("<br>") == 1
        assert "结果甲" in row["outcomes_md"] and "结果乙" in row["outcomes_md"]
        assert row["plans_md"].startswith("1.")

    def test_unknown_date_rendered_as_pending(self):
        dim = _intel([_calendar_entry(date="")])
        rows = _event_plans_view(dim)[0]
        row = rows[0]
        assert row["date"] == "日期待定"

    def test_empty_plans_show_placeholder(self):
        dim = _intel([_calendar_entry(plans=[])])
        rows = _event_plans_view(dim)[0]
        row = rows[0]
        assert row["plans_md"] == "—"

    def test_event_order_preserved(self):
        dim = _intel([_calendar_entry(event=f"事件{i}") for i in range(1, 4)])
        view = _event_plans_view(dim)[0]
        assert [r["event"] for r in view] == ["事件1", "事件2", "事件3"]


class TestEventTableInMarkdown:
    def _render(self, calendar: list[dict], *, follow_note: str = "操作条件以报告规则作战计划为准。") -> str:
        from jinja2 import Environment, FileSystemLoader, select_autoescape

        env = Environment(
            loader=FileSystemLoader("templates"),
            autoescape=select_autoescape(enabled_extensions=()),
            trim_blocks=True,
            lstrip_blocks=True,
        )
        template = env.get_template("event_plans.j2")
        return template.render(
            event_plans=_event_plans_view(_intel(calendar))[0],
            event_plan_follow_note=follow_note,
        )

    def test_render_markdown_contains_event_table(self):
        markdown = self._render(
            [
                _calendar_entry(
                    event="限售股解禁",
                    date="2026-11-15",
                    outcomes=["解禁后抛压集中：短期回调", "承接充分：平稳消化"],
                    plans=["解禁披露后核验实际减持规模与承接量", "对照解禁前 20 日均量跟踪抛压"],
                )
            ]
        )
        assert "| 日期 | 事件 | 可能结果 | 研究核验/跟踪 |" in markdown
        assert "解禁披露后核验实际减持规模与承接量" in markdown
        # 表格行数不被竖线/换行破坏
        row = next(line for line in markdown.splitlines() if "限售股解禁" in line)
        assert row.startswith("|") and row.count("|") >= 5

    def test_rendered_table_pipe_inside_cell_does_not_break_rows(self):
        markdown = self._render([_calendar_entry(event="事件|甲", outcomes=["结果|乙"])])
        rows = [line for line in markdown.splitlines() if line.startswith("|")]
        assert all(line.rstrip().endswith("|") for line in rows)

    def test_conditional_plan_keeps_unit_and_rule_hint_leaves_with_its_condition(self):
        """第十三轮：条件+动作是一个比较单位——同一事件里仅核验动词不同的同条件预案只留
        第一条，有条件与无条件各自保留；规则提示在条件原子拼接时按精确形态断开，条件后
        只带提示的预案连同条件一起取掉，「条件，合法核验，规则提示」保留完整的条件+核验。
        经真实 _parse_intel 采纳后进入事件表。"""
        hint = "操作条件以本报告规则作战计划为准"
        markdown = self._render([_calendar_entry(
            event="订单评审", date="2026-11-20", outcomes=["按期"],
            plans=[
                "若投产顺延，核验订单交期",
                "若投产顺延，核对订单交期",
                "核对订单交期",
                f"若工厂交接，{hint}。",
                f"若越南工厂投产顺延，核对订单交期，{hint}。",
            ],
        )])
        row = next(line for line in markdown.splitlines() if "订单评审" in line)
        plans = row.split("|")[4].replace("<br>", " ")
        assert plans.count("若投产顺延") == 1 and "若投产顺延，核验订单交期" in plans
        assert plans.count("订单交期") == 3  # 条件版一条 + 无条件一条 + 越南条件版一条
        assert "若越南工厂投产顺延，核对订单交期" in plans
        assert "若工厂交接" not in markdown and hint not in markdown

    def test_disclaimer_for_unpaired_lists(self):
        markdown = self._render([_calendar_entry(outcomes=["结果甲", "结果乙"], plans=["唯一核验动作"])])
        assert "不逐项配对" in markdown
