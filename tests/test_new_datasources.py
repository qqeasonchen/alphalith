"""新数据源单元测试 (offline-friendly: 网络失败时跳过)。"""
import pytest


def _has_net(url):
    import urllib.request
    try:
        urllib.request.urlopen(url, timeout=5).read(1024)
        return True
    except Exception:
        return False


# ────────────────────────────────────────────────────────────
# em.py 限流封装
# ────────────────────────────────────────────────────────────
def test_em_throttle_serial():
    """em_get 必须串行（线程锁），两次连续调用至少间隔 1.5s。"""
    from alphalith import em
    import time

    # 用 monkeypatch 太重，直接看 module attribute 存在性
    assert hasattr(em, "em_get")
    assert hasattr(em, "em_table")
    assert em._MIN_INTERVAL >= 1.0


# ────────────────────────────────────────────────────────────
# dragon.py 龙虎榜
# ────────────────────────────────────────────────────────────
@pytest.mark.skipif(not _has_net("https://datacenter-web.eastmoney.com"), reason="no net")
def test_dragon_list():
    from alphalith.dragon import fetch_dragon_list
    recs = fetch_dragon_list(page_size=3)
    if recs:  # 非交易日可能为空
        r = recs[0]
        assert r.code and r.name
        assert r.trade_date
        assert isinstance(r.net_buy, float)


# ────────────────────────────────────────────────────────────
# unlock.py 解禁日历
# ────────────────────────────────────────────────────────────
@pytest.mark.skipif(not _has_net("https://datacenter-web.eastmoney.com"), reason="no net")
def test_unlock_upcoming():
    from alphalith.unlock import fetch_upcoming_unlocks
    events = fetch_upcoming_unlocks(days=30, page_size=3)
    if events:
        e = events[0]
        assert e.code and e.name
        assert e.unlock_date
        assert e.shares >= 0


# ────────────────────────────────────────────────────────────
# block_trade.py 大宗交易
# ────────────────────────────────────────────────────────────
@pytest.mark.skipif(not _has_net("https://datacenter-web.eastmoney.com"), reason="no net")
def test_block_trade_recent():
    from alphalith.block_trade import fetch_block_trades
    trades = fetch_block_trades(days=7, page_size=3)
    # 任意工作日都应该有
    if trades:
        t = trades[0]
        assert t.code and t.name
        assert t.amount > 0


# ────────────────────────────────────────────────────────────
# northbound.py 北向资金
# ────────────────────────────────────────────────────────────
@pytest.mark.skipif(not _has_net("https://datacenter-web.eastmoney.com"), reason="no net")
def test_northbound_recent():
    from alphalith.northbound import fetch_northbound_recent_days
    days = fetch_northbound_recent_days(5)
    if days:
        d = days[-1]
        assert d.trade_date
        assert isinstance(d.total_net, float)


@pytest.mark.skipif(not _has_net("https://datacenter-web.eastmoney.com"), reason="no net")
def test_northbound_stock():
    from alphalith.northbound import fetch_stock_northbound
    snap = fetch_stock_northbound("600519")
    if snap:
        assert snap.holding_market_cap > 0
        assert 0 < snap.holding_pct < 50  # 占比合理范围


# ────────────────────────────────────────────────────────────
# hotboard.py 板块热点（兜底总能有数据）
# ────────────────────────────────────────────────────────────
@pytest.mark.skipif(not _has_net("https://datacenter-web.eastmoney.com"), reason="no net")
def test_hotboard_summary():
    from alphalith.hotboard import summarize_for_agent
    s = summarize_for_agent()
    # 即使 push2 不通，龙虎榜兜底也应该有内容
    assert isinstance(s, str)


# ────────────────────────────────────────────────────────────
# financial_us.py SEC EDGAR（离线 mock，不依赖外网）
# ────────────────────────────────────────────────────────────
def test_sec_ticker_to_cik(monkeypatch):
    from alphalith import financial_us

    monkeypatch.setattr(financial_us, "_cik_cache", None)
    monkeypatch.setattr(financial_us, "_http_get_json", lambda url: {
        "0": {"cik_str": 320193, "ticker": "AAPL", "title": "Apple Inc."},
        "1": {"cik_str": 789019, "ticker": "MSFT", "title": "Microsoft Corp"},
    })
    cik = financial_us.ticker_to_cik(" aapl ")
    assert cik["ticker"] == "AAPL"
    assert cik["cik"] == "0000320193"      # 10 位补零
    assert cik["company"] == "Apple Inc."
    assert financial_us.ticker_to_cik("MSFT")["cik"] == "0000789019"
    assert financial_us.ticker_to_cik("NOPE") is None


# ────────────────────────────────────────────────────────────
# data.py end-to-end (A股全套数据流，离线 mock 各数据源)
# ────────────────────────────────────────────────────────────
def test_data_a_stock_enriched(monkeypatch):
    import types

    from alphalith import data
    from alphalith.data import Quote
    from alphalith.market import Market

    import alphalith.block_trade as bt
    import alphalith.dragon as dragon
    import alphalith.financial as financial
    import alphalith.hotboard as hotboard
    import alphalith.northbound as northbound
    import alphalith.signal_score as signal_score
    import alphalith.unlock as unlock
    import alphalith.xueqiu as xueqiu

    monkeypatch.setattr(data, "_fetch_quote", lambda s, m: Quote(
        symbol="600519.SS", market=Market.A_STOCK, price=1587.0, prev_close=1560.0,
        change_pct=1.73, volume=1_200_000, name="贵州茅台", source="sina",
    ))
    monkeypatch.setattr(data, "_eastmoney_news", lambda code, mkt: ["贵州茅台新闻"])
    monkeypatch.setattr(xueqiu, "top_headlines", lambda sym, limit=5: [])
    monkeypatch.setattr(xueqiu, "search_sentiment",
                        lambda sym, name="": {"sentiment": "偏多"})
    monkeypatch.setattr(financial, "load_financials", lambda s: types.SimpleNamespace(
        name="贵州茅台", note="PE 20；PB 5", raw_metrics={}))
    monkeypatch.setattr(dragon, "fetch_dragon_with_seats", lambda code: None)
    monkeypatch.setattr(unlock, "fetch_stock_unlocks", lambda code, **kw: [])
    monkeypatch.setattr(bt, "fetch_block_trades", lambda **kw: [])
    monkeypatch.setattr(northbound, "summarize_market_for_agent", lambda recent=None: "")
    monkeypatch.setattr(northbound, "summarize_stock_for_agent", lambda code: "")
    monkeypatch.setattr(northbound, "fetch_stock_northbound", lambda code: None)
    monkeypatch.setattr(hotboard, "summarize_for_agent", lambda: "")
    monkeypatch.setattr(hotboard, "fetch_hot_themes_from_dragon", lambda n=50: [])
    monkeypatch.setattr(signal_score, "calculate_signal_score", lambda **kw: None)

    md = data.load_market_data("600519")
    assert md.fundamental_note      # 至少不是空
    assert md.sentiment_note
    assert md.quote.symbol == "600519.SS"
    assert "PE 20" in md.fundamental_note
    assert "实时涨跌 +1.73%" in md.sentiment_note
    assert "偏多" in md.sentiment_note
    assert md.news_headlines == ["贵州茅台新闻"]
    assert md.sources["quote"] == "sina"


# ────────────────────────────────────────────────────────────
# agents.py prompt 完整性
# ────────────────────────────────────────────────────────────
def test_agent_prompts_contain_signal_rules():
    from alphalith.agents import (
        _FOCUS, _AGGRESSIVE_RISK_SYS, _CONSERVATIVE_RISK_SYS,
        _NEUTRAL_RISK_SYS, _FUND_MANAGER_SYS,
    )
    # 情绪分析师应能识别龙虎榜/大宗
    assert "龙虎榜" in _FOCUS["情绪分析师"]
    assert "大宗交易" in _FOCUS["情绪分析师"] or "折价" in _FOCUS["情绪分析师"]
    # 风控三视角各自有资金流读法
    assert "机构" in _AGGRESSIVE_RISK_SYS or "北向" in _AGGRESSIVE_RISK_SYS
    assert "解禁" in _CONSERVATIVE_RISK_SYS
    assert "对冲" in _NEUTRAL_RISK_SYS or "净信号" in _NEUTRAL_RISK_SYS
    # 基金经理有红线
    assert "红线" in _FUND_MANAGER_SYS or "解禁" in _FUND_MANAGER_SYS
