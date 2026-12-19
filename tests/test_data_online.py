"""data.py 在线路径离线测试：假 akshare、_fetch_quote 非 fallback 时的新闻/情绪/基本面/
A 股资金流增强/信号评分、SEC 增强、北向持股字段传递（真实 bug 回归）。
"""
from __future__ import annotations

import datetime as _dt
import sys
import types

import pytest

from alphalith import data
from alphalith.data import MarketData, Quote
from alphalith.market import Market


# ---------- 假 akshare DataFrame ----------


class _Mask(list):
    pass


class _Col(list):
    def __eq__(self, other):
        return _Mask([v == other for v in self])

    def head(self, n):
        return _Col(self[:n])

    def tolist(self):
        return list(self)


class _DF:
    def __init__(self, rows):
        self._rows = rows

    @property
    def empty(self):
        return not self._rows

    @property
    def iloc(self):
        return self

    def __getitem__(self, key):
        if isinstance(key, _Mask):
            return _DF([r for r, keep in zip(self._rows, key) if keep])
        if isinstance(key, int):
            return self._rows[key]
        if isinstance(key, str):
            return _Col([r.get(key) for r in self._rows])
        raise TypeError(key)


def _install_fake_akshare(monkeypatch, *, a_rows=None, hk_rows=None, news=None):
    fake = types.SimpleNamespace(
        stock_zh_a_spot_em=lambda: _DF(a_rows or []),
        stock_hk_spot_em=lambda: _DF(hk_rows or []),
        stock_news_em=lambda symbol: _DF([{"新闻标题": t} for t in (news or [])]),
    )
    monkeypatch.setitem(sys.modules, "akshare", fake)
    return fake


# ---------- akshare 适配 ----------


def test_akshare_a_parses_row(monkeypatch):
    _install_fake_akshare(monkeypatch, a_rows=[{
        "代码": "600519", "名称": "贵州茅台", "最新价": "1587.0", "昨收": "1560.0",
        "涨跌幅": "1.73", "成交量": "1200000",
    }])
    q = data._akshare_a("600519.SS")
    assert q is not None
    assert q.symbol == "600519.SS"
    assert q.market == Market.A_STOCK
    assert q.price == 1587.0 and q.prev_close == 1560.0
    assert q.change_pct == pytest.approx(1.73)
    assert q.volume == 1_200_000 and q.name == "贵州茅台"
    assert q.source == "akshare"


def test_akshare_a_missing_row_or_import_error(monkeypatch):
    _install_fake_akshare(monkeypatch, a_rows=[{"代码": "000001"}])
    assert data._akshare_a("600519.SS") is None
    monkeypatch.setitem(sys.modules, "akshare", None)  # import akshare → ImportError
    assert data._akshare_a("600519.SS") is None


def test_akshare_a_bad_values_returns_none(monkeypatch):
    _install_fake_akshare(monkeypatch, a_rows=[{
        "代码": "600519", "名称": "贵州茅台", "最新价": "not-a-number",
        "昨收": "1560", "涨跌幅": "1", "成交量": "1",
    }])
    assert data._akshare_a("600519.SS") is None


def test_akshare_a_news(monkeypatch):
    _install_fake_akshare(monkeypatch, news=["标题1", "标题2", "标题3", "标题4", "标题5", "标题6"])
    assert data._akshare_a_news("600519") == ["标题1", "标题2", "标题3", "标题4", "标题5"]
    monkeypatch.setitem(sys.modules, "akshare", None)
    assert data._akshare_a_news("600519") == []


def test_akshare_hk_parses_row_and_misses(monkeypatch):
    _install_fake_akshare(monkeypatch, hk_rows=[{
        "代码": "00700", "名称": "腾讯控股", "最新价": "385.0", "昨收": "380.0",
        "涨跌幅": "1.32", "成交量": "20000000",
    }])
    q = data._akshare_hk("0700.HK")
    assert q is not None
    assert q.market == Market.HK_STOCK
    assert q.price == 385.0 and q.name == "腾讯控股" and q.source == "akshare"

    _install_fake_akshare(monkeypatch, hk_rows=[{"代码": "09988"}])
    assert data._akshare_hk("0700.HK") is None
    monkeypatch.setitem(sys.modules, "akshare", None)
    assert data._akshare_hk("0700.HK") is None


# ---------- load_market_data 在线路径 ----------


def _quote(symbol: str, market: Market, name: str = "贵州茅台", price: float = 1587.0) -> Quote:
    return Quote(
        symbol=symbol, market=market, price=price, prev_close=price * 0.985,
        change_pct=1.5, volume=1_200_000, name=name, source="sina",
    )


class _SigStub:
    total_score = 0.42
    suggestion = "偏多"
    to_markdown = "📊 资金流信号评分：+0.42 偏多"


def test_load_market_data_a_share_full_enrichment(monkeypatch):
    import alphalith.block_trade as bt
    import alphalith.dragon as dragon
    import alphalith.financial as financial
    import alphalith.hotboard as hotboard
    import alphalith.northbound as northbound
    import alphalith.signal_score as signal_score
    import alphalith.unlock as unlock
    import alphalith.xueqiu as xueqiu

    monkeypatch.setattr(data, "_fetch_quote", lambda s, m: _quote("600519.SS", Market.A_STOCK))
    monkeypatch.setattr(data, "_eastmoney_news", lambda code, mkt: ["新闻1", "新闻2"])
    monkeypatch.setattr(xueqiu, "top_headlines", lambda sym, limit=5: ["[雪球] 帖1", "新闻1"])
    monkeypatch.setattr(xueqiu, "search_sentiment", lambda sym, name="": {"sentiment": "雪球情绪偏多"})
    monkeypatch.setattr(financial, "load_financials", lambda s: types.SimpleNamespace(
        name="贵州茅台", note="PE 20；PB 5", raw_metrics={}))

    rec = dragon.DragonRecord(
        "600519", "贵州茅台", "2026-01-10", "涨幅偏离7%", 1587, 10.01, 1e9, 1e8, 2e8, 1e8,
        seats=[dragon.DragonSeat(1, "buy", "机构专用", 1e8, 1e8)],
    )
    monkeypatch.setattr(dragon, "fetch_dragon_with_seats", lambda code: rec)
    future = (_dt.date.today() + _dt.timedelta(days=3)).strftime("%Y-%m-%d")
    unlock_ev = unlock.UnlockEvent("600519", "贵州茅台", future, 1e8, 1.5e9, 0.5, 6.2, "定增")
    monkeypatch.setattr(unlock, "fetch_stock_unlocks", lambda code, **kw: [unlock_ev])
    monkeypatch.setattr(bt, "fetch_block_trades", lambda **kw: [
        bt.BlockTrade("600519", "贵州茅台", "2026-01-10", 1600, 1587, 0.82, 1e5, 1.6e8,
                      "机构专用", "某营业部")])
    monkeypatch.setattr(northbound, "summarize_market_for_agent",
                        lambda recent=None: "🔴 北向资金+10.00亿")
    stock_nb = northbound.StockNorthboundChange(
        code="600519", name="贵州茅台", trade_date="2026-01-10",
        holding_shares=8e7, holding_market_cap=1.2e11, holding_pct=4.5,
        cap_change_1d=12000, cap_change_5d=-5000,
    )
    monkeypatch.setattr(northbound, "fetch_stock_northbound", lambda code: stock_nb)
    monkeypatch.setattr(hotboard, "summarize_for_agent", lambda: "热门行业 Top5: 🔴 半导体 +3.00%")
    monkeypatch.setattr(hotboard, "fetch_hot_themes_from_dragon", lambda n=50: [("换手率", 2)])

    captured = {}

    def fake_calc(**kw):
        captured.update(kw)
        return _SigStub()

    monkeypatch.setattr(signal_score, "calculate_signal_score", fake_calc)

    md = data.load_market_data("600519")
    assert isinstance(md, MarketData)
    # 新闻去重 + 雪球头条追加
    assert md.news_headlines == ["新闻1", "新闻2", "[雪球] 帖1"]
    assert md.sources["quote"] == "sina"
    assert md.sources["news"] == "eastmoney"
    assert md.sources["xueqiu"] == "2 帖"
    # 基本面 + A 股信号附加
    assert "PE 20；PB 5" in md.fundamental_note
    for frag in ("龙虎榜", "解禁", "大宗交易", "北向资金", "热门行业"):
        assert frag in md.fundamental_note
    assert "📊 资金流信号评分" in md.fundamental_note
    # 情绪整合
    assert "实时涨跌 +1.50%" in md.sentiment_note
    assert "雪球情绪偏多" in md.sentiment_note
    assert "[资金流信号]" in md.sentiment_note
    assert "🔴 北向资金+10.00亿" in md.sentiment_note
    # 信号评分入参（含北向持股比例回归）
    assert captured["symbol"] == "600519"
    assert captured["dragon_rec"] is rec
    assert captured["block_trades"] and captured["block_trades"][0].code == "600519"
    assert captured["nb_summary"] == "🔴 北向资金+10.00亿"
    assert captured["nb_holding_pct"] == pytest.approx(4.5)
    assert captured["unlock_events"] == [unlock_ev]
    assert captured["hot_themes"] == ["换手率×2"]  # 元组归一化为 "关键词×次数"
    assert md.signal_score is not None and md.signal_score.total_score == 0.42
    # 历史摘要使用实时数据
    assert "贵州茅台" in md.history_summary and "1.50%" in md.history_summary


def test_load_market_data_a_share_extras_fail_isolated(monkeypatch):
    """龙虎榜/解禁/大宗/北向/热点/信号评分各自抛错时不影响主流程。"""
    import alphalith.block_trade as bt
    import alphalith.dragon as dragon
    import alphalith.financial as financial
    import alphalith.hotboard as hotboard
    import alphalith.northbound as northbound
    import alphalith.signal_score as signal_score
    import alphalith.unlock as unlock
    import alphalith.xueqiu as xueqiu

    monkeypatch.setattr(data, "_fetch_quote", lambda s, m: _quote("600519.SS", Market.A_STOCK))
    monkeypatch.setattr(data, "_eastmoney_news", lambda code, mkt: ["新闻"])
    monkeypatch.setattr(xueqiu, "top_headlines", lambda sym, limit=5: [])
    monkeypatch.setattr(xueqiu, "search_sentiment",
                        lambda sym, name="": (_ for _ in ()).throw(RuntimeError("xq down")))
    monkeypatch.setattr(financial, "load_financials",
                        lambda s: (_ for _ in ()).throw(RuntimeError("fin down")))
    monkeypatch.setattr(data, "_sina_a_fundamental", lambda code: "腾讯 A 股基本面兜底")
    monkeypatch.setattr(dragon, "fetch_dragon_with_seats",
                        lambda code: (_ for _ in ()).throw(RuntimeError("dragon")))
    monkeypatch.setattr(unlock, "fetch_stock_unlocks",
                        lambda code, **kw: (_ for _ in ()).throw(RuntimeError("unlock")))
    monkeypatch.setattr(bt, "fetch_block_trades",
                        lambda **kw: (_ for _ in ()).throw(RuntimeError("bt")))
    monkeypatch.setattr(northbound, "summarize_market_for_agent",
                        lambda recent=None: (_ for _ in ()).throw(RuntimeError("nb")))
    monkeypatch.setattr(northbound, "fetch_stock_northbound",
                        lambda code: (_ for _ in ()).throw(RuntimeError("nb")))
    monkeypatch.setattr(hotboard, "summarize_for_agent",
                        lambda: (_ for _ in ()).throw(RuntimeError("hb")))
    monkeypatch.setattr(hotboard, "fetch_hot_themes_from_dragon", lambda n=50: [])
    monkeypatch.setattr(signal_score, "calculate_signal_score",
                        lambda **kw: (_ for _ in ()).throw(RuntimeError("score")))

    md = data.load_market_data("600519")
    assert md.fundamental_note == "腾讯 A 股基本面兜底"
    assert md.signal_score is None
    assert md.sentiment_note == "实时涨跌 +1.50%"
    assert md.news_headlines == ["新闻"]
    assert "xueqiu" not in md.sources


def test_load_market_data_a_share_empty_news_fallback(monkeypatch):
    import alphalith.financial as financial
    import alphalith.signal_score as signal_score
    import alphalith.xueqiu as xueqiu
    import alphalith.dragon as dragon
    import alphalith.unlock as unlock
    import alphalith.block_trade as bt
    import alphalith.northbound as northbound
    import alphalith.hotboard as hotboard

    monkeypatch.setattr(data, "_fetch_quote", lambda s, m: _quote("600519.SS", Market.A_STOCK))
    monkeypatch.setattr(data, "_eastmoney_news", lambda code, mkt: [])
    monkeypatch.setattr(xueqiu, "top_headlines", lambda sym, limit=5: [])
    monkeypatch.setattr(xueqiu, "search_sentiment", lambda sym, name="": {"sentiment": "中性"})
    monkeypatch.setattr(financial, "load_financials", lambda s: types.SimpleNamespace(
        name="贵州茅台", note="PE 20", raw_metrics={}))
    monkeypatch.setattr(dragon, "fetch_dragon_with_seats", lambda code: None)
    monkeypatch.setattr(unlock, "fetch_stock_unlocks", lambda code, **kw: [])
    monkeypatch.setattr(bt, "fetch_block_trades", lambda **kw: [])
    monkeypatch.setattr(northbound, "summarize_market_for_agent", lambda recent=None: "")
    monkeypatch.setattr(northbound, "fetch_stock_northbound", lambda code: None)
    monkeypatch.setattr(hotboard, "summarize_for_agent", lambda: "")
    monkeypatch.setattr(hotboard, "fetch_hot_themes_from_dragon", lambda n=50: [])
    monkeypatch.setattr(signal_score, "calculate_signal_score",
                        lambda **kw: _SigStub())

    md = data.load_market_data("600519")
    assert md.news_headlines == ["贵州茅台 暂无实时新闻流，已降级"]
    assert md.sources["news"] == "fallback"
    # 无信号附加时情绪只有实时涨跌 + 雪球
    assert md.sentiment_note == "实时涨跌 +1.50%；中性"
    assert md.fundamental_note.startswith("PE 20")


def test_load_market_data_us_reddit_and_sec_extra(monkeypatch):
    import alphalith.financial as financial
    import alphalith.reddit as reddit

    monkeypatch.setattr(data, "_fetch_quote",
                        lambda s, m: _quote("NASDAQ:NVDA", Market.US_STOCK, name="英伟达", price=145.0))
    monkeypatch.setattr(data, "_eastmoney_news", lambda code, mkt: ["美股新闻"])
    monkeypatch.setattr(reddit, "search_ticker", lambda ticker, limit=10: [
        {"subreddit": "wallstreetbets", "title": "NVDA to the moon", "score": 100},
        {"subreddit": "stocks", "title": "NVDA earnings beat", "score": 50},
    ])
    monkeypatch.setattr(reddit, "sentiment_score", lambda posts: {"sentiment": "Reddit 偏多"})
    monkeypatch.setattr(financial, "load_financials", lambda s: types.SimpleNamespace(
        name="英伟达", note="PE 50", raw_metrics={
            "sec_revenue_ttm": 60_000_000_000,
            "sec_net_income_ttm": 20_000_000_000,
            "sec_rd_ttm": 5_000_000_000,
            "sec_ocf_ttm": 15_000_000_000,
        }))

    md = data.load_market_data("NVDA")
    assert md.news_headlines == [
        "美股新闻",
        "[r/wallstreetbets] NVDA to the moon",
        "[r/stocks] NVDA earnings beat",
    ]
    assert md.sources["reddit"] == "2 帖"
    assert md.sentiment_note == "实时涨跌 +1.50%；Reddit 偏多"
    assert "SEC: 营收TTM $60.0B 净利TTM $20.0B R&D $5.0B OCF $15.0B" in md.fundamental_note
    assert md.signal_score is None  # 非 A 股不算资金流评分
    assert "NVDA" in md.history_summary or "英伟达" in md.history_summary


def test_load_market_data_us_reddit_failure_keeps_news(monkeypatch):
    import alphalith.financial as financial
    import alphalith.reddit as reddit

    monkeypatch.setattr(data, "_fetch_quote",
                        lambda s, m: _quote("NASDAQ:NVDA", Market.US_STOCK, name="英伟达", price=145.0))
    monkeypatch.setattr(data, "_eastmoney_news", lambda code, mkt: ["美股新闻"])
    monkeypatch.setattr(reddit, "search_ticker",
                        lambda ticker, limit=10: (_ for _ in ()).throw(RuntimeError("reddit")))
    monkeypatch.setattr(financial, "load_financials", lambda s: types.SimpleNamespace(
        name="英伟达", note="PE 50", raw_metrics={}))

    md = data.load_market_data("NVDA")
    assert md.news_headlines == ["美股新闻"]
    assert "reddit" not in md.sources
    assert md.sentiment_note == "实时涨跌 +1.50%"
    assert md.fundamental_note == "PE 50"


def test_load_market_data_hk_uses_xueqiu_and_hk_fundamental_fallback(monkeypatch):
    import alphalith.financial as financial
    import alphalith.xueqiu as xueqiu

    monkeypatch.setattr(data, "_fetch_quote",
                        lambda s, m: _quote("0700.HK", Market.HK_STOCK, name="腾讯控股", price=385.0))
    monkeypatch.setattr(data, "_eastmoney_news", lambda code, mkt: [])
    monkeypatch.setattr(xueqiu, "top_headlines", lambda sym, limit=5: ["[雪球] 腾讯回购"])
    monkeypatch.setattr(xueqiu, "search_sentiment", lambda sym, name="": {"sentiment": "偏多"})
    monkeypatch.setattr(financial, "load_financials", lambda s: types.SimpleNamespace(
        name="", note="", raw_metrics={}))
    monkeypatch.setattr(data, "_eastmoney_hk_fundamental", lambda code: "PE 18；总市值 HK$35000亿")

    md = data.load_market_data("0700.HK")
    assert md.news_headlines == ["[雪球] 腾讯回购"]
    assert "xueqiu" in md.sources
    assert md.fundamental_note == "PE 18；总市值 HK$35000亿"
    assert md.sentiment_note == "实时涨跌 +1.50%；偏多"


def test_load_market_data_fundamental_fallback_per_market(monkeypatch):
    import alphalith.financial as financial
    import alphalith.reddit as reddit
    import alphalith.xueqiu as xueqiu

    monkeypatch.setattr(financial, "load_financials", lambda s: types.SimpleNamespace(
        name="", note="", raw_metrics={}))
    monkeypatch.setattr(data, "_eastmoney_news", lambda code, mkt: ["n"])
    monkeypatch.setattr(xueqiu, "top_headlines", lambda sym, limit=5: [])
    monkeypatch.setattr(xueqiu, "search_sentiment", lambda sym, name="": {"sentiment": "中性"})
    monkeypatch.setattr(reddit, "search_ticker", lambda ticker, limit=10: [])
    monkeypatch.setattr(reddit, "sentiment_score", lambda posts: {"sentiment": "中性"})

    # A 股（隔离网络型增强数据源）
    import alphalith.block_trade as bt
    import alphalith.dragon as dragon
    import alphalith.hotboard as hotboard
    import alphalith.northbound as northbound
    import alphalith.signal_score as signal_score
    import alphalith.unlock as unlock

    monkeypatch.setattr(dragon, "fetch_dragon_with_seats", lambda code: None)
    monkeypatch.setattr(unlock, "fetch_stock_unlocks", lambda code, **kw: [])
    monkeypatch.setattr(bt, "fetch_block_trades", lambda **kw: [])
    monkeypatch.setattr(northbound, "summarize_market_for_agent", lambda recent=None: "")
    monkeypatch.setattr(northbound, "fetch_stock_northbound", lambda code: None)
    monkeypatch.setattr(hotboard, "summarize_for_agent", lambda: "")
    monkeypatch.setattr(hotboard, "fetch_hot_themes_from_dragon", lambda n=50: [])
    monkeypatch.setattr(signal_score, "calculate_signal_score", lambda **kw: None)

    monkeypatch.setattr(data, "_fetch_quote",
                        lambda s, m: _quote("600519.SS", Market.A_STOCK))
    monkeypatch.setattr(data, "_sina_a_fundamental", lambda code: "")
    md_a = data.load_market_data("600519")
    assert md_a.fundamental_note == "基本面数据未获取"
    assert md_a.signal_score is None

    # 美股
    monkeypatch.setattr(data, "_fetch_quote",
                        lambda s, m: _quote("NASDAQ:NVDA", Market.US_STOCK, name="英伟达", price=145.0))
    monkeypatch.setattr(data, "_eastmoney_us_fundamental", lambda code: "")
    md_u = data.load_market_data("NVDA")
    assert md_u.fundamental_note == "基本面数据未获取"
