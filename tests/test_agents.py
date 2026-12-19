"""agents.py 离线测试：JSON 解析、分析师/摘要/辩论/经理/交易员/风控/基金经理。

全部用 FakeLLM 返回脚本化回复，覆盖成功路径、尾行 JSON 提取、无 JSON 降级、
正则降级与 LLM 抛异常时的降级逻辑。
"""
from __future__ import annotations

import json

import pytest

from alphalith import agents
from alphalith.agents import (
    _parse_analyst,
    _parse_json,
    _parse_risk_reply,
    _safe_chat,
    make_snapshot,
    run_analysts,
    run_debate,
    run_fund_manager,
    run_research_manager,
    run_risk_reviews,
    run_situation_summariser,
    run_trader,
)
from alphalith.data import MarketData, Quote
from alphalith.market import Market
from alphalith.schema import (
    AgentReport,
    DebateRound,
    ManagerReport,
    RiskReview,
    TraderReport,
)


class FakeLLM:
    def __init__(self, replies=None):
        self.replies = list(replies or [])
        self.calls: list[tuple[str, str]] = []

    def chat(self, prompt: str, system: str = "") -> str:
        self.calls.append((prompt, system))
        r = self.replies.pop(0) if self.replies else "默认回复"
        if isinstance(r, BaseException):
            raise r
        return r


@pytest.fixture
def md() -> MarketData:
    return MarketData(
        quote=Quote(
            symbol="600519.SS", market=Market.A_STOCK, price=1587.0,
            prev_close=1560.0, change_pct=1.73, volume=1_200_000,
            name="贵州茅台", source="fallback",
        ),
        history_summary="均线多头排列",
        news_headlines=["新闻A", "新闻B"],
        sentiment_note="情绪偏多",
        fundamental_note="PE 25 倍",
    )


# ---------------- _parse_json ----------------


def test_parse_json_empty_returns_none():
    assert _parse_json("") is None
    assert _parse_json("   ") is None


def test_parse_json_direct():
    assert _parse_json('{"a": 1}') == {"a": 1}


def test_parse_json_markdown_fenced():
    text = '分析如下：\n```json\n{"stance": "bullish", "confidence": 0.8}\n```'
    assert _parse_json(text) == {"stance": "bullish", "confidence": 0.8}


def test_parse_json_embedded_object_with_braces_in_strings():
    text = '前缀 {"a": "x}y{z", "b": {"c": 2}} 后缀 {"ignored": 1}'
    assert _parse_json(text) == {"a": "x}y{z", "b": {"c": 2}}


def test_parse_json_returns_none_on_garbage():
    assert _parse_json("完全没有 JSON") is None


# ---------------- _parse_analyst ----------------


def test_parse_analyst_trailing_json_line():
    reply = "# 技术分析\n均线多头\n\n结论偏多\n\n" + json.dumps(
        {"stance": "bullish", "confidence": 0.82}
    )
    r = _parse_analyst(reply, "技术分析师")
    assert r.name == "技术分析师"
    assert r.stance == "bullish"
    assert r.confidence == pytest.approx(0.82)
    assert "结论偏多" in r.full_text
    assert '"stance"' not in r.full_text
    assert r.summary.startswith("# 技术分析") or "技术分析" in r.summary


def test_parse_analyst_trailing_json_invalid_values_fall_back():
    reply = "正文\n" + json.dumps({"stance": "sideways", "confidence": "abc"})
    r = _parse_analyst(reply, "基本面分析师")
    assert r.stance == "neutral"
    assert r.confidence == pytest.approx(0.6)
    assert r.full_text == "正文"


def test_parse_analyst_pure_json_reply():
    reply = json.dumps(
        {"stance": "bearish", "confidence": 0.4, "summary": "JSON 摘要"}
    )
    r = _parse_analyst(reply, "新闻分析师")
    assert r.stance == "bearish"
    assert r.confidence == pytest.approx(0.4)
    assert r.summary == "JSON 摘要"


def test_parse_analyst_regression_text_fallback():
    reply = "这是一段普通文本，整体看空\n置信度：0.75"
    r = _parse_analyst(reply, "情绪分析师")
    assert r.stance == "bearish"
    assert r.confidence == pytest.approx(0.75)


def test_parse_analyst_text_fallback_bad_confidence():
    reply = "整体看多\n置信度：abc"
    r = _parse_analyst(reply, "情绪分析师")
    assert r.stance == "bullish"
    assert r.confidence == pytest.approx(0.6)


def test_parse_analyst_clamps_confidence_and_truncates():
    reply = "正文" + "字" * 9000 + "\n" + json.dumps(
        {"stance": "bullish", "confidence": 5.0}
    )
    r = _parse_analyst(reply, "技术分析师")
    assert r.confidence == 1.0
    assert len(r.full_text) == 8000
    assert len(r.summary) <= 200


# ---------------- run_analysts ----------------


def test_run_analysts_handles_reply_and_exception(md):
    good = "看多\n" + json.dumps({"stance": "bullish", "confidence": 0.9})
    llm = FakeLLM([good, ValueError("boom"), good, good])
    reports = run_analysts(llm, md)
    assert len(reports) == 4
    assert [r.name for r in reports] == agents._FOCUS_KEYS
    assert reports[0].stance == "bullish" and reports[0].confidence == 0.9
    assert reports[1].stance == "neutral" and reports[1].confidence == 0.5
    assert "调用失败(ValueError)" in reports[1].summary
    assert all(r.stance in ("bullish", "bearish", "neutral") for r in reports)
    assert len(llm.calls) == 4
    assert all("你是严谨、可量化的金融分析师" in c[1] for c in llm.calls)


# ---------------- make_snapshot ----------------


def test_make_snapshot_contains_core_fields(md):
    md.signal_score = None
    snap = make_snapshot(md)
    assert "600519" in snap
    assert "新闻A" in snap


# ---------------- run_situation_summariser ----------------


def test_situation_summariser_parses_json(md):
    reports = [
        AgentReport(name="技术分析师", stance="bullish", confidence=0.8, summary="均线多头")
    ]
    reply = json.dumps({
        "snapshot_text": "多空分歧加大，整体偏多",
        "key_drivers": ["驱动1", "驱动2", "驱动3", "驱动4"],
        "uncertainties": ["分歧1", "分歧2", "分歧3"],
    })
    llm = FakeLLM([reply])
    s = run_situation_summariser(llm, md, reports)
    assert s.snapshot_text == "多空分歧加大，整体偏多"
    assert s.key_drivers == ["驱动1", "驱动2", "驱动3"]
    assert s.uncertainties == ["分歧1", "分歧2"]


def test_situation_summariser_degrades_on_exception(md):
    reports = [
        AgentReport(name="技术分析师", stance="bullish", confidence=0.8, summary="均线多头")
    ]
    llm = FakeLLM([RuntimeError("llm down")])
    s = run_situation_summariser(llm, md, reports)
    assert "技术分析师" in s.snapshot_text
    assert s.key_drivers and "不足" in s.key_drivers[0]
    assert s.uncertainties


def test_situation_summariser_degrades_on_non_json(md):
    reports = [
        AgentReport(name="技术分析师", stance="bullish", confidence=0.8, summary="均线多头")
    ]
    llm = FakeLLM(["不是 JSON"])
    s = run_situation_summariser(llm, md, reports)
    assert "技术分析师" in s.snapshot_text
    assert s.uncertainties == ["摘要降级：LLM 调用失败或 JSON 解析异常"]


def test_situation_summariser_uses_reply_prefix_when_json_missing_fields(md):
    reports = [
        AgentReport(name="技术分析师", stance="bullish", confidence=0.8, summary="均线多头")
    ]
    llm = FakeLLM([json.dumps({"key_drivers": []})])
    s = run_situation_summariser(llm, md, reports)
    assert s.key_drivers == []
    assert s.uncertainties == []


# ---------------- run_debate / _safe_chat ----------------


def test_safe_chat_success_and_exception():
    assert _safe_chat(FakeLLM(["  hi  "]), "p", "s") == "hi"
    assert _safe_chat(FakeLLM([ValueError("bad")]), "p", "s") == "调用失败(ValueError)"


def test_run_debate_zero_rounds_returns_empty(md):
    llm = FakeLLM()
    assert run_debate(llm, md, [], rounds=0) == []
    assert llm.calls == []


def test_run_debate_two_rounds_builds_context(md):
    reports = [
        AgentReport(name="技术分析师", stance="bullish", confidence=0.8, summary="均线多头")
    ]
    llm = FakeLLM(["多头1", "空头1", "多头2", "空头2"])
    rounds = run_debate(llm, md, reports, rounds=2)
    assert len(rounds) == 2
    assert rounds[0] == DebateRound(bull="多头1", bear="空头1")
    assert rounds[1] == DebateRound(bull="多头2", bear="空头2")
    # 第一轮多头 prompt 不含前一轮全文，第二轮含
    assert "前一轮辩论全文" not in llm.calls[0][0]
    assert "前一轮辩论全文" in llm.calls[2][0]
    assert "多头1" in llm.calls[2][0] and "空头1" in llm.calls[2][0]
    assert "你上一轮论点被对方这样攻击" in llm.calls[2][0]
    # 空头 prompt 总是包含本轮多头发言
    assert "多头: 多头1" in llm.calls[1][0]
    assert "多头: 多头2" in llm.calls[3][0]
    # system prompt 区分多空
    assert "多头研究员" in llm.calls[0][1]
    assert "空头研究员" in llm.calls[1][1]


def test_run_debate_truncates_long_messages(md):
    llm = FakeLLM(["B" * 900, "S" * 900])
    rounds = run_debate(llm, md, [], rounds=1)
    assert len(rounds[0].bull) == 600
    assert len(rounds[0].bear) == 600


# ---------------- run_research_manager ----------------


def test_research_manager_success_with_metadata(md):
    reply = "# 研究经理报告\n核心矛盾\n\n" + json.dumps({
        "stance": "bearish", "confidence": 0.7,
        "key_points": ["k1", "k2", "k3", "k4", "k5", "k6"],
    })
    llm = FakeLLM([reply])
    m = run_research_manager(llm, md, [], [])
    assert m.stance == "bearish"
    assert m.confidence == pytest.approx(0.7)
    assert m.key_points == ["k1", "k2", "k3", "k4", "k5"]
    assert "研究经理报告" in m.full_text
    assert "stance" not in m.full_text
    assert "核心矛盾" in m.summary
    # 无辩论时 prompt 含（无辩论）
    assert "（无辩论）" in llm.calls[0][0]


def test_research_manager_plain_reply_defaults(md):
    llm = FakeLLM(["仅一段纯文本汇总"])
    m = run_research_manager(llm, md, [], [DebateRound(bull="b", bear="s")])
    assert m.stance == "neutral"
    assert m.confidence == pytest.approx(0.5)
    assert m.key_points == []
    assert m.summary == "仅一段纯文本汇总"
    assert "轮次 1" in llm.calls[0][0]


def test_research_manager_exception_degrades(md):
    llm = FakeLLM([RuntimeError("boom")])
    m = run_research_manager(llm, md, [], [])
    assert m.stance == "neutral"
    assert m.confidence == pytest.approx(0.5)
    assert "研究经理调用失败(RuntimeError)" in m.summary


# ---------------- run_trader ----------------


def test_trader_success_with_metadata(md):
    manager = ManagerReport(summary="经理摘要")
    reply = "## 交易计划\n分批建仓\n\n" + json.dumps({
        "action": "buy", "confidence": 0.8, "position_pct": 0.3,
        "entry_strategy": "分两批", "reasoning": "趋势向上",
    })
    llm = FakeLLM([reply])
    t = run_trader(llm, md, manager)
    assert t.action == "buy"
    assert t.confidence == pytest.approx(0.8)
    assert t.position_pct == pytest.approx(0.3)
    assert t.entry_strategy == "分两批"
    assert t.reasoning == "趋势向上"
    assert "交易计划" in t.full_text
    assert "action" not in t.full_text


def test_trader_invalid_action_and_plain_text_defaults(md):
    manager = ManagerReport(summary="经理摘要")
    llm = FakeLLM(["普通文本计划\n第二行"])
    t = run_trader(llm, md, manager)
    assert t.action == "hold"
    assert t.confidence == pytest.approx(0.3)
    assert t.position_pct == 0.0
    assert t.reasoning == "普通文本计划 第二行"


def test_trader_exception_degrades(md):
    manager = ManagerReport(summary="经理摘要")
    t = run_trader(FakeLLM([RuntimeError("x")]), md, manager)
    assert t.action == "hold"
    assert t.confidence == 0.0
    assert "交易员调用失败(RuntimeError)" in t.reasoning


def test_trader_sell_target_position_clamped(md):
    reply = "正文\n" + json.dumps({
        "action": "sell", "confidence": 9.9, "position_pct": -1.0,
    })
    t = run_trader(FakeLLM([reply]), md, ManagerReport(summary="m"))
    assert t.action == "sell" and t.confidence == 1.0 and t.position_pct == 0.0
    assert t.reasoning == "正文"


# ---------------- 风控 ----------------


def test_parse_risk_reply_with_metadata():
    reply = "## 风控报告\n风险点\n\n" + json.dumps({
        "verdict": "reject", "analysis": "风险过高", "modifications": "减仓一半",
    })
    v, a, full, mods = _parse_risk_reply(reply)
    assert v == "reject" and a == "风险过高" and mods == "减仓一半"
    assert "风控报告" in full and "verdict" not in full


def test_parse_risk_reply_invalid_verdict_defaults_approve():
    reply = "正文\n" + json.dumps({"verdict": "maybe", "analysis": "无"})
    v, a, full, mods = _parse_risk_reply(reply)
    assert v == "approve"
    assert a == "无"
    assert mods == ""


def test_parse_risk_reply_plain_text():
    v, a, full, mods = _parse_risk_reply("第一行\n第二行")
    assert v == "approve"
    assert a == "第一行 第二行"
    assert full == "第一行\n第二行"
    assert mods == ""


def test_parse_risk_reply_metadata_without_analysis_falls_back_to_text():
    reply = "## 四、最终裁决\n批准\n" + json.dumps({"verdict": "modify"})
    v, a, full, mods = _parse_risk_reply(reply)
    assert v == "modify"
    assert a == "四、最终裁决 批准"
    assert mods == ""


def test_run_risk_reviews_success(md):
    manager = ManagerReport(summary="m")
    trader = TraderReport(action="buy", confidence=0.8, position_pct=0.3,
                          entry_strategy="市价", reasoning="看好")
    replies = [
        "激进报告\n" + json.dumps({"verdict": "approve", "analysis": "激进通过"}),
        "保守报告\n" + json.dumps({"verdict": "reject", "analysis": "保守拒绝"}),
        "中立报告\n" + json.dumps({"verdict": "modify", "analysis": "中立修改"}),
    ]
    llm = FakeLLM(replies)
    risk = run_risk_reviews(llm, md, manager, trader)
    assert risk.aggressive_stance == "approve"
    assert risk.conservative_stance == "reject"
    assert risk.neutral_stance == "modify"
    assert risk.aggressive == "激进通过"
    assert risk.conservative == "保守拒绝"
    assert risk.neutral == "中立修改"
    assert "激进报告" in risk.aggressive_full
    assert "保守报告" in risk.conservative_full
    assert "中立报告" in risk.neutral_full
    assert len(llm.calls) == 3
    assert "激进型风控官" in llm.calls[0][0] and "保守型风控官" in llm.calls[1][0]


def test_run_risk_reviews_exception_degrades(md):
    manager = ManagerReport(summary="m")
    trader = TraderReport(action="buy", confidence=0.8, position_pct=0.3)
    llm = FakeLLM([RuntimeError("a"), RuntimeError("b"), RuntimeError("c")])
    risk = run_risk_reviews(llm, md, manager, trader)
    assert risk.aggressive_stance == "approve"
    assert risk.conservative_stance == "approve"
    assert risk.neutral_stance == "approve"
    assert "调用失败(RuntimeError)" in risk.aggressive
    assert "调用失败(RuntimeError)" in risk.conservative
    assert "调用失败(RuntimeError)" in risk.neutral
    assert risk.aggressive_full == "" and risk.neutral_full == ""


# ---------------- 基金经理 ----------------


def _risk():
    return RiskReview(
        aggressive="激进通过", aggressive_stance="approve",
        conservative="保守拒绝", conservative_stance="reject",
        neutral="中立修改", neutral_stance="modify",
        conservative_full="保守全文",
    )


def test_fund_manager_success(md):
    trader = TraderReport(action="buy", confidence=0.8, position_pct=0.3,
                          entry_strategy="市价", reasoning="看好")
    reply = "## 最终交易决策\n同意买入\n\n" + json.dumps({
        "final_action": "buy", "final_confidence": 0.9, "final_position_pct": 0.4,
    })
    llm = FakeLLM([reply])
    fm = run_fund_manager(llm, md, ManagerReport(summary="m", full_text="经理全文"), trader, _risk())
    assert fm["action"] == "buy"
    assert fm["confidence"] == pytest.approx(0.9)
    assert fm["position_pct"] == pytest.approx(0.4)
    assert "最终交易决策" in fm["reasoning"]
    assert "最终交易决策" in fm["full_text"]
    assert "final_action" not in fm["full_text"]
    prompt = llm.calls[0][0]
    assert "经理全文" in prompt
    assert "保守全文" in prompt


def test_fund_manager_no_json_defaults_from_trader(md):
    risk = _risk()
    trader_sell = TraderReport(action="sell", confidence=0.7, position_pct=0.2,
                               entry_strategy="", reasoning="")
    fm = run_fund_manager(FakeLLM(["纯文本裁定"]), md, ManagerReport(summary="m"),
                          trader_sell, risk)
    assert fm["action"] == "sell"
    assert fm["confidence"] == pytest.approx(0.3)
    assert fm["position_pct"] == 0.0
    assert fm["reasoning"] == "纯文本裁定"

    trader_buy = TraderReport(action="buy", confidence=0.9, position_pct=0.5)
    fm2 = run_fund_manager(FakeLLM(["纯文本裁定"]), md, ManagerReport(summary="m"),
                           trader_buy, risk)
    assert fm2["action"] == "hold"  # 无 JSON 时 buy 降级为 hold


def test_fund_manager_invalid_action_falls_back(md):
    reply = "正文\n" + json.dumps({
        "final_action": "short", "final_confidence": 0.6, "final_position_pct": 0.5,
    })
    fm = run_fund_manager(FakeLLM([reply]), md, ManagerReport(summary="m"),
                          TraderReport(action="sell", confidence=0.7), _risk())
    assert fm["action"] == "sell"  # 非法 action 保留 trader.action
    assert fm["confidence"] == pytest.approx(0.6)
    assert fm["position_pct"] == pytest.approx(0.5)


def test_fund_manager_malformed_numeric_fields_keep_defaults(md):
    reply = "正文\n" + json.dumps({
        "final_action": "buy", "final_confidence": "high", "final_position_pct": "大半",
    })
    fm = run_fund_manager(FakeLLM([reply]), md, ManagerReport(summary="m"),
                          TraderReport(action="hold", confidence=0.7), _risk())
    assert fm["action"] == "buy"
    assert fm["confidence"] == pytest.approx(0.3)
    assert fm["position_pct"] == 0.0


def test_research_manager_and_trader_malformed_numeric_fields(md):
    m = run_research_manager(
        FakeLLM(["正文\n" + json.dumps({"stance": "bullish", "confidence": "高"})]),
        md, [], [],
    )
    assert m.stance == "bullish"
    assert m.confidence == pytest.approx(0.5)

    t = run_trader(
        FakeLLM(["正文\n" + json.dumps({"action": "buy", "confidence": "高", "position_pct": "半仓"})]),
        md, ManagerReport(summary="m"),
    )
    assert t.action == "buy"
    assert t.confidence == pytest.approx(0.3)
    assert t.position_pct == 0.0


def test_fund_manager_exception_degrades(md):
    fm = run_fund_manager(
        FakeLLM([RuntimeError("down")]), md, ManagerReport(summary="m"),
        TraderReport(action="buy", confidence=0.9), _risk(),
    )
    assert fm["action"] == "hold"
    assert fm["confidence"] == pytest.approx(0.3)
    assert fm["position_pct"] == 0.0
    assert "基金经理调用失败(RuntimeError)" in fm["reasoning"]
    assert fm["full_text"] == ""

    fm2 = run_fund_manager(
        FakeLLM([RuntimeError("down")]), md, ManagerReport(summary="m"),
        TraderReport(action="sell", confidence=0.9), _risk(),
    )
    assert fm2["action"] == "sell"
