"""core.py 降级分支测试：每一层 LLM 调用抛错时的兜底，以及 SSE 生成器等价路径。"""
from __future__ import annotations

import pytest

import alphalith.core as core
from alphalith.data import MarketData, Quote
from alphalith.market import Market
from alphalith.schema import (
    AgentReport,
    ManagerReport,
    RiskReview,
    SituationSummary,
    TraderReport,
)


@pytest.fixture
def md() -> MarketData:
    return MarketData(
        quote=Quote(
            symbol="600519.SS", market=Market.A_STOCK, price=1587.0,
            prev_close=1560.0, change_pct=1.73, volume=1_200_000,
            name="贵州茅台", source="fallback",
        ),
        history_summary="均线多头",
        news_headlines=["新闻"],
        sentiment_note="偏多",
        fundamental_note="PE 25",
    )


@pytest.fixture
def isolated_core(monkeypatch, md):
    """让 core 使用固定 md + StubLLM，隔离 journal。"""
    from alphalith.llm import StubLLM

    monkeypatch.setattr(core, "load_market_data", lambda s: md)
    monkeypatch.setattr(core, "get_llm", lambda: StubLLM())
    saved = []
    monkeypatch.setattr(core.journal, "save", lambda d: saved.append(d))
    return saved


def _boom(*a, **k):
    raise RuntimeError("layer down")


def test_analyze_all_layers_degrade(monkeypatch, isolated_core):
    for name in (
        "run_analysts", "run_situation_summariser", "run_debate",
        "run_research_manager", "run_trader", "run_risk_reviews",
        "run_fund_manager",
    ):
        monkeypatch.setattr(core, name, _boom)
    d = core.analyze("600519", depth="standard", persist=False)
    assert len(d.agent_reports) == 4
    assert all("降级" in r.summary for r in d.agent_reports)
    assert "降级" in d.situation_summary.snapshot_text
    assert d.debate == []
    assert "降级" in d.manager_report.summary
    assert d.trader_report.action == "hold"
    assert d.trader_report.confidence == 0.0
    assert d.risk_reviews[0].aggressive_stance == "approve"
    assert d.action == "hold"
    assert "基金经理调用失败" in d.reasoning
    assert d.risk_reviews[0].final_verdict == d.reasoning


def test_analyze_risk_veto_turns_buy_into_hold(monkeypatch, isolated_core, md):
    """买入但 round_lot 后 0 股 → 风控否决改 hold 并追加理由。"""
    monkeypatch.setattr(core, "run_analysts", lambda llm, m: [
        AgentReport(name=k, stance="neutral", confidence=0.5, summary="s")
        for k in core._FOCUS_KEYS
    ])
    monkeypatch.setattr(core, "run_situation_summariser",
                        lambda llm, m, r: SituationSummary(snapshot_text="ok"))
    monkeypatch.setattr(core, "run_debate", lambda llm, m, r, n: [])
    monkeypatch.setattr(core, "run_research_manager",
                        lambda llm, m, r, d: ManagerReport(summary="m"))
    monkeypatch.setattr(core, "run_trader", lambda llm, m, mgr: TraderReport(action="buy"))
    monkeypatch.setattr(core, "run_risk_reviews",
                        lambda llm, m, mgr, t: RiskReview())
    monkeypatch.setattr(core, "run_fund_manager", lambda llm, m, mgr, t, r: {
        "action": "buy", "confidence": 0.8, "position_pct": 0.1,
        "reasoning": "原始理由", "full_text": "全文",
    })
    # A 股最小 100 股：让 round_lot 返回 0
    rules = core.get_rules(Market.A_STOCK)
    monkeypatch.setattr(rules, "round_lot", lambda symbol, shares: 0)
    d = core.analyze("600519", depth="quick", persist=False)
    assert d.action == "hold"
    assert d.suggested_shares == 0
    assert "风控否决：建议手数 < 最小交易单位" in d.reasoning
    assert d.risk_reviews[0].final_verdict == d.reasoning
    assert d.risk_reviews[0].fund_manager_full == "全文"


def test_analyze_buy_uses_position_sizing(monkeypatch, isolated_core, md):
    """action=buy 且正常手数时按 10000*position_pct/entry 算股数并收费用。"""
    monkeypatch.setattr(core, "run_analysts", lambda llm, m: [
        AgentReport(name=k, stance="neutral", confidence=0.5, summary="s")
        for k in core._FOCUS_KEYS
    ])
    monkeypatch.setattr(core, "run_situation_summariser",
                        lambda llm, m, r: SituationSummary(snapshot_text="ok"))
    monkeypatch.setattr(core, "run_debate", lambda llm, m, r, n: [])
    monkeypatch.setattr(core, "run_research_manager",
                        lambda llm, m, r, d: ManagerReport(summary="m"))
    monkeypatch.setattr(core, "run_trader", lambda llm, m, mgr: TraderReport(action="buy"))
    monkeypatch.setattr(core, "run_risk_reviews",
                        lambda llm, m, mgr, t: RiskReview())
    monkeypatch.setattr(core, "run_fund_manager", lambda llm, m, mgr, t, r: {
        "action": "buy", "confidence": 0.8, "position_pct": 0.5,
        "reasoning": "理由", "full_text": "",
    })
    md.quote.price = 10.0  # 低价股：int(10000*0.5/10)=500 股，满足最小 100 股
    d = core.analyze("600519", depth="quick", persist=False)
    assert d.action == "buy"
    assert d.suggested_shares == 500
    assert d.fees.total > 0
    assert d.fees.breakeven_pct > 0
    assert d.take_profit == pytest.approx(d.entry_price * 1.06)
    assert d.stop_loss == pytest.approx(d.entry_price * 0.97)


def test_analyze_with_sse_all_layers_degrade(monkeypatch, isolated_core):
    for name in (
        "run_analysts", "run_situation_summariser", "run_debate",
        "run_research_manager", "run_trader", "run_risk_reviews",
        "run_fund_manager",
    ):
        monkeypatch.setattr(core, name, _boom)
    events = list(core.analyze_with_sse("600519", depth="quick", persist=False))
    progress = [e for e in events if e["type"] == "progress"]
    result = [e for e in events if e["type"] == "result"][0]["decision"]
    assert len(progress) >= 10
    assert len(result.agent_reports) == 4
    assert "降级" in result.situation_summary.snapshot_text
    assert result.debate == []
    assert result.manager_report.summary == "研究经理降级"
    assert result.trader_report.action == "hold"
    assert result.risk_reviews[0].aggressive == "降级"
    assert result.action == "hold"
    assert "基金经理" not in result.reasoning  # 降级文案为 "降级 hold"
    assert result.reasoning == "降级 hold"


def test_analyze_with_sse_risk_veto(monkeypatch, isolated_core):
    monkeypatch.setattr(core, "run_analysts", lambda llm, m: [
        AgentReport(name=k, stance="neutral", confidence=0.5, summary="s")
        for k in core._FOCUS_KEYS
    ])
    monkeypatch.setattr(core, "run_situation_summariser",
                        lambda llm, m, r: SituationSummary(snapshot_text="ok"))
    monkeypatch.setattr(core, "run_debate", lambda llm, m, r, n: [])
    monkeypatch.setattr(core, "run_research_manager",
                        lambda llm, m, r, d: ManagerReport(summary="m"))
    monkeypatch.setattr(core, "run_trader", lambda llm, m, mgr: TraderReport(action="buy"))
    monkeypatch.setattr(core, "run_risk_reviews",
                        lambda llm, m, mgr, t: RiskReview())
    monkeypatch.setattr(core, "run_fund_manager", lambda llm, m, mgr, t, r: {
        "action": "buy", "confidence": 0.8, "position_pct": 0.2,
        "reasoning": "ok", "full_text": "fm-full",
    })
    rules = core.get_rules(Market.A_STOCK)
    monkeypatch.setattr(rules, "round_lot", lambda symbol, shares: 0)
    events = list(core.analyze_with_sse("600519", depth="quick", persist=False))
    d = [e for e in events if e["type"] == "result"][0]["decision"]
    assert d.action == "hold"
    assert "风控否决：最小交易单位不满足" in d.risk_reviews[0].final_verdict
    assert d.risk_reviews[0].fund_manager_full == "fm-full"
    assert d.situation_summary.snapshot_text == "ok"


def test_analyze_with_sse_signal_score_appended(offline, monkeypatch):
    from alphalith.llm import StubLLM
    from alphalith.signal_score import CompositeSignal, SignalScore

    md = MarketData(
        quote=Quote(
            symbol="600519.SS", market=Market.A_STOCK, price=1587.0,
            prev_close=1560.0, change_pct=1.73, volume=1_200_000,
            name="贵州茅台", source="fallback",
        ),
        history_summary="h", news_headlines=["n"], sentiment_note="s",
        fundamental_note="f",
    )
    cs = CompositeSignal(symbol="600519.SS")
    cs.add(SignalScore("dragon", 0.5, "机构净买"))
    cs.calculate()
    md.signal_score = cs
    monkeypatch.setattr(core, "load_market_data", lambda s: md)
    monkeypatch.setattr(core, "get_llm", lambda: StubLLM())
    events = list(core.analyze_with_sse("600519", depth="quick", persist=False))
    d = [e for e in events if e["type"] == "result"][0]["decision"]
    assert "资金流信号评分" in d.situation_summary.snapshot_text
    assert d.extra["signal_score_total"] == pytest.approx(cs.total_score)
    assert d.extra["signal_suggestion"] == cs.suggestion
