"""core.py 7 层 13 节点流水线离线测试（StubLLM + fallback 行情）。"""
import json

import pytest

from alphalith import analyze, journal
from alphalith.core import analyze_with_sse
from alphalith.data import MarketData, Quote
from alphalith.market import Market, UnknownSymbolError
from alphalith.schema import Decision
from alphalith.signal_score import CompositeSignal, SignalScore


def test_analyze_offline_quick(offline):
    steps = []
    d = analyze(
        "茅台", depth="quick", persist=False,
        progress_cb=lambda name, i, total: steps.append((name, i, total)),
    )
    assert isinstance(d, Decision)
    assert d.adp_version == "1.0"
    assert d.symbol == "600519.SS"
    assert d.market == Market.A_STOCK
    assert d.currency == "CNY"
    assert d.action in ("buy", "sell", "hold")
    assert 0.0 <= d.confidence <= 1.0
    assert len(d.agent_reports) == 4
    assert d.entry_price > 0
    assert d.stop_loss < d.entry_price < d.take_profit
    # 7 步进度回调
    assert len(steps) == 7
    assert [s[1] for s in steps] == list(range(1, 8))
    assert all(s[2] == 7 for s in steps)
    # 元信息
    assert d.extra["depth"] == "quick"
    assert d.extra["llm"] == "stub"
    assert d.extra["llm_calls"] > 0
    assert d.extra["llm_total_tokens"] > 0
    # 可 JSON 序列化
    json.dumps(d.to_adp_json(), ensure_ascii=False)


@pytest.mark.parametrize(
    "sym,market,currency",
    [
        ("0700.HK", Market.HK_STOCK, "HKD"),
        ("NVDA", Market.US_STOCK, "USD"),
    ],
)
def test_analyze_offline_other_markets(offline, sym, market, currency):
    d = analyze(sym, depth="quick", persist=False)
    assert d.market == market
    assert d.currency == currency
    assert d.action in ("buy", "sell", "hold")


def test_analyze_persists_to_journal(offline, tmp_path):
    d = analyze("600519", depth="quick", persist=True)
    rows = journal.history(symbol=d.symbol, limit=5)
    assert len(rows) >= 1
    assert rows[0]["id"] == d.id
    assert journal.db_path().startswith(str(tmp_path))


def test_analyze_unknown_symbol_raises(offline):
    with pytest.raises(UnknownSymbolError):
        analyze("不存在的中文公司", depth="quick", persist=False)


def test_analyze_with_sse_events(offline):
    events = list(analyze_with_sse("600519", depth="quick", persist=False))
    progress = [e for e in events if e["type"] == "progress"]
    results = [e for e in events if e["type"] == "result"]
    assert len(results) == 1
    assert isinstance(results[0]["decision"], Decision)
    assert len(progress) >= 10
    assert all("message" in e and "total" in e for e in progress)
    assert any("基金经理" in e["message"] or "分析师" in e["message"] for e in progress)
    # 分析师完成事件带 4 位分析师
    analyst_events = [e for e in progress if "analysts" in e]
    assert len(analyst_events) == 1
    assert len(analyst_events[0]["analysts"]) == 4


def test_signal_score_injected_into_snapshot(offline, monkeypatch):
    """A 股 signal_score 的 Markdown 必须进入形势摘要与 extra（v0.4.1 回归修复）。"""
    import alphalith.core as core

    md = MarketData(
        quote=Quote(
            symbol="600519.SS", market=Market.A_STOCK, price=1587.0,
            prev_close=1560.0, change_pct=1.73, volume=1_200_000,
            name="贵州茅台", source="fallback",
        ),
        history_summary="测试历史摘要：均线多头排列",
        news_headlines=["测试新闻一", "测试新闻二"],
        sentiment_note="测试情绪偏多",
        fundamental_note="PE 25 倍，ROE 30%",
    )
    sig = CompositeSignal(symbol="600519.SS")
    sig.add(SignalScore("dragon", 0.8, "机构净买"))
    sig.add(SignalScore("northbound", -0.4, "北向流出"))
    sig.calculate()
    md.signal_score = sig

    monkeypatch.setattr(core, "load_market_data", lambda s: md)
    d = core.analyze("600519", depth="quick", persist=False)
    assert "资金流信号评分" in d.situation_summary.snapshot_text
    assert d.extra["signal_score_total"] == pytest.approx(sig.total_score)
    assert d.extra["signal_suggestion"] == sig.suggestion


def test_signal_score_absent_for_non_a_share(offline, monkeypatch):
    import alphalith.core as core

    md = MarketData(
        quote=Quote(
            symbol="NASDAQ:NVDA", market=Market.US_STOCK, price=145.0,
            prev_close=143.0, change_pct=1.4, volume=50_000_000,
            name="NVDA", source="fallback",
        ),
        history_summary="测试",
        news_headlines=["n"],
        sentiment_note="s",
        fundamental_note="f",
    )
    monkeypatch.setattr(core, "load_market_data", lambda s: md)
    d = core.analyze("NVDA", depth="quick", persist=False)
    assert d.extra["signal_score_total"] is None
    assert "资金流信号评分" not in d.situation_summary.snapshot_text
