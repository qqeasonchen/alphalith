"""em.py / unlock.py / dragon.py / block_trade.py / hotboard.py / northbound.py 离线测试。

全部通过 monkeypatch em_table / urlopen 完成解析、降级、缓存与摘要逻辑验证。
"""
from __future__ import annotations

import datetime as _dt
import json
import sqlite3

import pytest

from alphalith import block_trade, dragon, em, hotboard, northbound, unlock


# ════════════════════════════════════════════════════════════════
# em.py
# ════════════════════════════════════════════════════════════════


class FakeResp:
    def __init__(self, body: bytes):
        self._body = body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        return self._body


@pytest.fixture(autouse=True)
def _fast_em(monkeypatch):
    """em 限流/退避不真睡。"""
    sleeps = []
    monkeypatch.setattr(em.time, "sleep", lambda s: sleeps.append(s))
    yield sleeps


def test_em_get_builds_url_and_headers(monkeypatch):
    captured = {}

    def fake_urlopen(req, timeout=12.0):
        captured["url"] = req.full_url
        captured["headers"] = dict(req.header_items())
        captured["timeout"] = timeout
        return FakeResp(b'{"success": true}')

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    out = em.em_get("https://x.test/api", {"a": 1, "f": "(1,2)", "c": ","},
                    headers={"X-Test": "1"}, timeout=5)
    assert out == {"success": True}
    assert captured["url"].startswith("https://x.test/api?")
    assert "c=," in captured["url"]
    assert "f=(1,2)" in captured["url"]
    assert captured["timeout"] == 5
    assert captured["headers"].get("X-test") == "1"
    assert any(k.lower() == "user-agent" for k in captured["headers"])


def test_em_get_appends_with_ampersand_when_query_exists(monkeypatch):
    urls = []
    monkeypatch.setattr("urllib.request.urlopen",
                        lambda req, timeout=12.0: (urls.append(req.full_url), FakeResp(b'{"ok": 1}'))[1])
    assert em.em_get("https://x.test/api?k=v", {"p": "q"}) == {"ok": 1}
    assert urls[0] == "https://x.test/api?k=v&p=q"


def test_em_get_strips_jsonp(monkeypatch):
    monkeypatch.setattr("urllib.request.urlopen",
                        lambda req, timeout=12.0: FakeResp(b'callback({"a": 1})'))
    assert em.em_get("https://x.test/j") == {"a": 1}
    monkeypatch.setattr("urllib.request.urlopen",
                        lambda req, timeout=12.0: FakeResp(b'jQuery12345({"b": 2})'))
    assert em.em_get("https://x.test/j") == {"b": 2}


def test_em_get_retries_then_succeeds(monkeypatch, _fast_em):
    calls = {"n": 0}

    def flaky(req, timeout=12.0):
        calls["n"] += 1
        if calls["n"] == 1:
            raise OSError("blocked")
        return FakeResp(b'{"success": true}')

    monkeypatch.setattr("urllib.request.urlopen", flaky)
    assert em.em_get("https://x.test/api") == {"success": True}
    assert calls["n"] == 2
    # 第一次失败后退避 2.0s
    assert 2.0 in _fast_em


def test_em_get_returns_none_after_all_retries(monkeypatch, _fast_em):
    calls = {"n": 0}

    def always_fail(req, timeout=12.0):
        calls["n"] += 1
        raise OSError("down")

    monkeypatch.setattr("urllib.request.urlopen", always_fail)
    assert em.em_get("https://x.test/api", retries=1) is None
    assert calls["n"] == 2
    assert [s for s in _fast_em if s >= 2.0] == [2.0, 4.0]


def test_em_table_builds_params_and_returns_data(monkeypatch):
    captured = {}

    def fake_get(url, params=None, **kw):
        captured["url"] = url
        captured["params"] = params
        return {"success": True, "result": {"data": [{"A": 1}, {"A": 2}]}}

    monkeypatch.setattr(em, "em_get", fake_get)
    rows = em.em_table(
        "RPT_X", columns="C1,C2", page=2, page_size=20,
        sort_col="DT", sort_order=1, filters="(X=1)", extra={"foo": "bar"},
    )
    assert rows == [{"A": 1}, {"A": 2}]
    assert captured["url"] == "https://datacenter-web.eastmoney.com/api/data/v1/get"
    p = captured["params"]
    assert p["reportName"] == "RPT_X"
    assert p["columns"] == "C1,C2"
    assert p["pageNumber"] == 2 and p["pageSize"] == 20
    assert p["sortColumns"] == "DT" and p["sortTypes"] == 1
    assert p["filter"] == "(X=1)"
    assert p["foo"] == "bar"
    assert p["source"] == "WEB" and p["client"] == "WEB"


def test_em_table_handles_failure_shapes(monkeypatch):
    monkeypatch.setattr(em, "em_get", lambda *a, **k: None)
    assert em.em_table("R") == []
    monkeypatch.setattr(em, "em_get", lambda *a, **k: {"success": False})
    assert em.em_table("R") == []
    monkeypatch.setattr(em, "em_get", lambda *a, **k: {"success": True})
    assert em.em_table("R") == []
    monkeypatch.setattr(em, "em_get", lambda *a, **k: {"success": True, "result": {"data": None}})
    assert em.em_table("R") == []


# ════════════════════════════════════════════════════════════════
# unlock.py
# ════════════════════════════════════════════════════════════════


def test_unlock_fetch_upcoming_and_stock_filters(monkeypatch):
    calls = []

    def fake_table(report, **kw):
        calls.append((report, kw))
        return [{
            "SECURITY_CODE": "600519",
            "SECURITY_NAME_ABBR": "贵州茅台",
            "FREE_DATE": "2026-01-15 00:00:00",
            "LIFT_NUM": "1000000",
            "CURRENT_FREE_CAP": "1500000000",
            "TOTAL_RATIO": "0.5",
            "FREE_RATIO": "6.2",
            "ABLITE_NAME": "首发原股东限售股份",
        }]

    monkeypatch.setattr(unlock, "em_table", fake_table)
    ev = unlock.fetch_upcoming_unlocks(days=30, page_size=50)
    assert len(ev) == 1
    assert ev[0].code == "600519" and ev[0].name == "贵州茅台"
    assert ev[0].unlock_date == "2026-01-15"
    assert ev[0].shares == 1_000_000
    assert ev[0].ratio_of_float == pytest.approx(6.2)
    assert ev[0].type == "首发原股东限售股份"
    assert calls[0][0] == "RPT_LIFT_STAGE"
    assert calls[0][1]["sort_col"] == "FREE_DATE" and calls[0][1]["sort_order"] == 1
    assert "FREE_DATE>=" in calls[0][1]["filters"]
    assert calls[0][1]["page_size"] == 50

    ev2 = unlock.fetch_stock_unlocks("600519", future_days=10, history_days=20)
    assert ev2[0].to_dict()["code"] == "600519"
    assert 'SECURITY_CODE="600519"' in calls[1][1]["filters"]
    assert calls[1][1]["page_size"] == 50


def test_unlock_parse_fallbacks():
    today = _dt.date.today().strftime("%Y-%m-%d")
    e = unlock._parse({
        "SECURITY_CODE": "000001",
        "SECURITY_NAME": "平安银行",
        "FREE_DATE": today,
        "LIFT_MARKET_CAP": 500_000_000,
        "BATCH_TYPE_NAME": "定增股份",
    })
    assert e.name == "平安银行"
    assert e.market_cap == 500_000_000
    assert e.type == "定增股份"
    assert e.shares == 0 and e.ratio_of_float == 0
    empty = unlock._parse({})
    assert empty.unlock_date == "" and empty.code == ""


def test_unlock_summarize_for_agent():
    assert "未来无解禁安排" in unlock.summarize_for_agent([], "600519")
    today = _dt.date.today()
    past = unlock.UnlockEvent("600519", "贵州茅台", "2020-01-01", 1e8, 1e9, 1, 1, "首发")
    assert "未来无解禁安排" in unlock.summarize_for_agent([past], "600519")

    def ev(days, ratio, cap=1e8, shares=1e8):
        d = (today + _dt.timedelta(days=days)).strftime("%Y-%m-%d")
        return unlock.UnlockEvent("600519", "贵州茅台", d, shares, cap, 1, ratio, "定增")

    s1 = unlock.summarize_for_agent([ev(1, 6.0), ev(5, 1.0)], "600519")
    assert "⚠️抛压偏大" in s1
    assert "未来共 2 笔" in s1
    assert "6.00%" in s1
    s2 = unlock.summarize_for_agent([ev(1, 3.0)], "600519")
    assert "注意抛压" in s2 and "⚠️" not in s2
    s3 = unlock.summarize_for_agent([ev(1, 1.0)], "600519")
    assert "抛压" not in s3


# ════════════════════════════════════════════════════════════════
# dragon.py
# ════════════════════════════════════════════════════════════════


def _dragon_row(**over):
    row = {
        "SECURITY_CODE": "600519",
        "SECURITY_NAME_ABBR": "贵州茅台",
        "TRADE_DATE": "2026-01-10 00:00:00",
        "EXPLANATION": "日价格涨幅偏离值达到7%",
        "CLOSE_PRICE": "1587.00",
        "CHANGE_RATE": "10.01",
        "BILLBOARD_DEAL_AMT": "123456789",
        "BILLBOARD_NET_AMT": "23456789",
        "BILLBOARD_BUY_AMT": "80000000",
        "BILLBOARD_SELL_AMT": "56543211",
    }
    row.update(over)
    return row


def test_dragon_fetch_list_with_date_and_code(monkeypatch):
    calls = []
    monkeypatch.setattr(dragon, "em_table", lambda report, **kw: (calls.append((report, kw)), [_dragon_row()])[1])
    recs = dragon.fetch_dragon_list(trade_date="2026-01-10", code="600519", page_size=5)
    assert len(recs) == 1
    r = recs[0]
    assert r.code == "600519" and r.name == "贵州茅台"
    assert r.trade_date == "2026-01-10"
    assert r.reason == "日价格涨幅偏离值达到7%"
    assert r.close == 1587.0 and r.change_pct == 10.01
    assert r.net_buy == 23456789 and r.buy_amount == 80000000
    kw = calls[0][1]
    assert "TRADE_DATE>='2026-01-10 00:00:00'" in kw["filters"]
    assert 'SECURITY_CODE="600519"' in kw["filters"]
    assert kw["page_size"] == 5 and kw["sort_order"] == -1
    assert len(calls) == 1


def test_dragon_fetch_list_falls_back_when_today_empty(monkeypatch):
    calls = []

    def fake(report, **kw):
        calls.append(kw)
        if len(calls) == 1:
            return []
        return [_dragon_row(TRADE_DATE="2026-01-09 00:00:00", EXPLAIN="换手率异常")]

    monkeypatch.setattr(dragon, "em_table", fake)
    recs = dragon.fetch_dragon_list()
    assert len(calls) == 2
    assert "filters" not in calls[1]
    assert recs[0].trade_date == "2026-01-09"
    # 显式 trade_date 且无数据 → 不回溯
    calls.clear()
    monkeypatch.setattr(dragon, "em_table", lambda report, **kw: (calls.append(kw), [])[1])
    assert dragon.fetch_dragon_list(trade_date="2026-01-10") == []
    assert len(calls) == 1


def test_dragon_fetch_list_parse_fallbacks(monkeypatch):
    row = {k: v for k, v in _dragon_row().items() if k not in (
        "SECURITY_NAME_ABBR", "EXPLANATION", "CLOSE_PRICE", "CHANGE_RATE",
        "BILLBOARD_DEAL_AMT", "BILLBOARD_NET_AMT", "BILLBOARD_BUY_AMT",
        "BILLBOARD_SELL_AMT", "TRADE_DATE",
    )}
    row.update({"SECURITY_NAME": "备用名", "EXPLAIN": "备用原因"})
    monkeypatch.setattr(dragon, "em_table", lambda report, **kw: [row])
    r = dragon.fetch_dragon_list(trade_date="2026-01-10")[0]
    assert r.name == "备用名" and r.reason == "备用原因"
    assert r.trade_date == "" and r.close == 0 and r.net_buy == 0


def test_dragon_seats_and_record_helpers(monkeypatch):
    calls = []

    def fake(report, **kw):
        calls.append((report, kw))
        if report.endswith("BUY"):
            return [{"RANK": 1, "OPERATEDEPT_NAME": "机构专用", "BUY_AMT": 5000, "NET_AMT": 5000},
                    {"RANK": 2, "OPERATEDEPT_NAME": "某游资", "BUY_AMT": 3000, "NET_AMT": 2000}]
        return [{"RANK": 1, "OPERATEDEPT_NAME": "机构专用", "SELL_AMT": 4000, "NET_AMT": -4000},
                {"RANK": 2, "OPERATEDEPT_NAME": "某券商", "SELL_AMT": 1000, "NET_AMT": -500}]

    monkeypatch.setattr(dragon, "em_table", fake)
    seats = dragon.fetch_seats("600519", "2026-01-10")
    assert len(seats) == 4
    assert [s.side for s in seats] == ["buy", "buy", "sell", "sell"]
    assert seats[0].branch == "机构专用" and seats[0].amount == 5000 and seats[0].net == 5000
    assert seats[2].amount == 4000 and seats[2].net == -4000
    assert calls[0][1]["sort_col"] == "BUY_AMT" and calls[1][1]["sort_col"] == "SELL_AMT"
    assert calls[0][1]["sort_order"] == -1 and calls[0][1]["page_size"] == 10

    rec = dragon.DragonRecord(
        code="600519", name="贵州茅台", trade_date="2026-01-10", reason="涨幅",
        close=1587, change_pct=10.0, turnover=123, net_buy=5000, buy_amount=8000,
        sell_amount=3000, seats=seats,
    )
    assert rec.has_institution is True
    assert rec.institution_net == 1000  # 5000 + (-4000)
    d = rec.to_dict()
    assert d["seats"][0]["branch"] == "机构专用"
    assert dragon.DragonSeat(1, "buy", "x", 1, 1).to_dict()["side"] == "buy"

    line = dragon.summarize_for_agent(rec)
    assert "净买入" in line and "机构净 +0.00亿" in line
    rec2 = dragon.DragonRecord("1", "N", "2026-01-10", "r", 1, -2.0, 0, -123456789,
                               0, 0, seats=[])
    line2 = dragon.summarize_for_agent(rec2)
    assert "净卖出" in line2 and "机构净" not in line2
    assert dragon.summarize_for_agent(None) == ""


def test_dragon_with_seats(monkeypatch):
    rec = dragon.DragonRecord("600519", "贵州茅台", "2026-01-10", "r", 1, 1, 1, 1, 1, 1)
    monkeypatch.setattr(dragon, "fetch_dragon_list", lambda **kw: [])
    assert dragon.fetch_dragon_with_seats("600519") is None
    monkeypatch.setattr(dragon, "fetch_dragon_list", lambda **kw: [rec])
    monkeypatch.setattr(dragon, "fetch_seats",
                        lambda code, date: [dragon.DragonSeat(1, "buy", "机构专用", 100, 100)])
    got = dragon.fetch_dragon_with_seats("600519", "2026-01-10")
    assert got is rec and len(got.seats) == 1


# ════════════════════════════════════════════════════════════════
# block_trade.py
# ════════════════════════════════════════════════════════════════


def test_block_trade_filters_and_parse(monkeypatch):
    calls = []

    def fake(report, **kw):
        calls.append((report, kw))
        return [
            {"SECURITY_CODE": "600519", "SECURITY_NAME_ABBR": "贵州茅台",
             "TRADE_DATE": "2026-01-10 00:00:00", "DEAL_PRICE": "1600",
             "CLOSE_PRICE": "1587", "DEAL_VOLUME": "10000", "DEAL_AMT": "16000000",
             "BUYER_NAME": "机构专用", "SELLER_NAME": "某营业部"},
            {"SECURITY_CODE": "000001", "SECURITY_NAME": "平安银行",
             "TRADE_DATE": "2026-01-09", "DEAL_PRICE": "10", "CLOSE_PRICE": "0",
             "BUY_DEPT_NAME": "买部", "SELL_DEPT_NAME": "卖部"},
        ]

    monkeypatch.setattr(block_trade, "em_table", fake)
    out = block_trade.fetch_block_trades(code="600519", trade_date="2026-01-10")
    assert len(out) == 2
    t0, t1 = out
    assert t0.name == "贵州茅台" and t0.trade_date == "2026-01-10"
    assert t0.premium == pytest.approx((1600 / 1587 - 1) * 100)
    assert t0.buy_branch == "机构专用" and t0.sell_branch == "某营业部"
    assert t1.premium == 0.0  # close=0 防除零
    assert t1.buy_branch == "买部" and t1.sell_branch == "卖部" and t1.name == "平安银行"
    assert t1.to_dict()["code"] == "000001"
    kw = calls[0][1]
    assert kw["filters"].startswith("(TRADE_DATE='2026-01-10')")
    assert 'SECURITY_CODE="600519"' in kw["filters"]
    assert kw["page_size"] == 50

    out2 = block_trade.fetch_block_trades(days=7)
    assert calls[1][1]["filters"].startswith("(TRADE_DATE>='")
    assert "SECURITY_CODE" not in calls[1][1]["filters"]
    assert len(out2) == 2


def test_block_trade_summarize_for_agent():
    assert block_trade.summarize_for_agent([], "600519") == "大宗交易: 近期无记录（600519）"
    assert block_trade.summarize_for_agent([]) == "大宗交易: 近期无记录（全市场）"

    def t(price, close, amount, buy="营业部A", sell="营业部B", name="贵州茅台"):
        return block_trade.BlockTrade(
            "600519", name, "2026-01-10", price, close,
            (price / close - 1) * 100, 100, amount, buy, sell,
        )

    premium = block_trade.summarize_for_agent([t(110, 100, 2e8, buy="机构专用")])
    assert "整体溢价（接盘意愿强）" in premium
    assert "机构席位: 买1/卖0" in premium
    assert "最大单: 贵州茅台(600519)" in premium
    premium_both = block_trade.summarize_for_agent([t(110, 100, 1e8, buy="机构专用", sell="机构专用")])
    assert "机构席位: 买1/卖1" in premium_both
    discount = block_trade.summarize_for_agent([t(90, 100, 1e8)])
    assert "整体折价（出货压力）" in discount
    assert "机构席位" not in discount
    flat = block_trade.summarize_for_agent([t(100, 100, 1e8), t(100.5, 100, 3e8, name="平安银行")])
    assert "平价" in flat
    assert "最大单: 平安银行" in flat


# ════════════════════════════════════════════════════════════════
# hotboard.py
# ════════════════════════════════════════════════════════════════


def test_hotboard_summary():
    pos = hotboard.HotBoard(name="半导体", code="BK1", change_pct=3.21,
                            main_inflow=12345.0, leading_stock="中芯国际", source="push2")
    assert pos.summary.startswith("🔴 半导体 +3.21%")
    assert "主力+1.23亿" in pos.summary
    assert "[领涨: 中芯国际]" in pos.summary

    neg = hotboard.HotBoard(name="煤炭", code="BK2", change_pct=-2.0, main_inflow=0.0)
    assert neg.summary == "🟢 煤炭 -2.00%"
    neg_flow = hotboard.HotBoard(name="银行", change_pct=0.0, main_inflow=-20000.0)
    assert "主力-2.00亿" in neg_flow.summary
    assert "🔴" in neg_flow.summary


def test_push2_clist_parses_and_handles_failure(monkeypatch):
    captured = {}

    def fake_urlopen(req, timeout=10):
        captured["url"] = req.full_url
        captured["headers"] = dict(req.header_items())
        return FakeResp(json.dumps({"data": {"diff": [{"f14": "半导体", "f12": "BK1",
                                                       "f3": 2.5, "f62": 1000, "f128": "中芯"}]}}).encode())

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    rows = hotboard._push2_clist("m:90+t:3", "f3", 5)
    assert len(rows) == 1 and rows[0]["f14"] == "半导体"
    assert "pz=5" in captured["url"] and "fid=f3" in captured["url"]
    assert "fs=m%3A90%2Bt%3A3" in captured["url"]
    assert captured["headers"].get("User-agent", "").startswith("Mozilla")

    def fail(req, timeout=10):
        raise OSError("blocked")

    monkeypatch.setattr("urllib.request.urlopen", fail)
    assert hotboard._push2_clist("m:90+t:3") == []

    class BadResp(FakeResp):
        pass

    monkeypatch.setattr("urllib.request.urlopen", lambda req, timeout=10: FakeResp(b"not json"))
    assert hotboard._push2_clist("m:90+t:3") == []


def test_fetch_top_industries_and_concepts(monkeypatch):
    calls = []

    def fake(fs_value, sort_field="f3", page_size=15):
        calls.append((fs_value, sort_field, page_size))
        return [{"f14": "板块", "f12": "BK1", "f3": "1.5", "f62": None, "f128": "龙头"}]

    monkeypatch.setattr(hotboard, "_push2_clist", fake)
    inds = hotboard.fetch_top_industries(3)
    assert inds[0].name == "板块" and inds[0].code == "BK1"
    assert inds[0].change_pct == 1.5 and inds[0].main_inflow == 0.0
    assert inds[0].leading_stock == "龙头" and inds[0].source == "push2"
    cons = hotboard.fetch_top_concepts(4)
    assert cons[0].source == "push2"
    assert calls == [("m:90+t:3", "f3", 3), ("m:90+t:1", "f3", 4)]


def test_hot_themes_from_dragon(monkeypatch):
    reasons = [
        "连续三个交易日收盘价格涨幅偏离值累计达到20%",
        "日价格涨幅偏离值达到7%",
        "日换手率达到20%的证券",
        "日换手率达到30%的证券",
        "新股上市首日",
        "ST股票异常波动",
        "退市整理期",
        "连续三个交易日收盘价格涨幅偏离值累计达到30%",
        "普通原因",
    ]
    recs = [dragon.DragonRecord("1", "N", "d", r, 1, 1, 1, 1, 1, 1) for r in reasons]
    monkeypatch.setattr(dragon, "fetch_dragon_list", lambda page_size=50: recs)
    themes = hotboard.fetch_hot_themes_from_dragon(50)
    as_dict = dict(themes)
    assert as_dict["连续三个交易日"] == 2
    assert as_dict["日价格涨幅偏离值"] == 1
    assert as_dict["换手率"] == 2
    assert as_dict["ST"] == 1 and as_dict["退市"] == 1 and as_dict["新股"] == 1
    assert as_dict["大涨上榜(累计20%)"] == 2  # 20% 出现在 2 条原因里
    assert as_dict["巨涨上榜(累计30%)"] == 2  # 30% 出现在 2 条原因里
    # most_common 降序
    counts = [v for _, v in themes]
    assert counts == sorted(counts, reverse=True)
    assert len(themes) <= 8


def test_summarize_for_agent(monkeypatch):
    b1 = hotboard.HotBoard(name="半导体", change_pct=2.0, source="push2")
    b2 = hotboard.HotBoard(name="AI", change_pct=-1.0, source="push2")

    monkeypatch.setattr(hotboard, "fetch_top_industries", lambda n=5: [b1])
    monkeypatch.setattr(hotboard, "fetch_top_concepts", lambda n=5: [b2])
    out = hotboard.summarize_for_agent()
    assert "热门行业 Top5: 🔴 半导体 +2.00%" in out
    assert "热门概念 Top5: 🟢 AI -1.00%" in out

    monkeypatch.setattr(hotboard, "fetch_top_industries", lambda n=5: [])
    monkeypatch.setattr(hotboard, "fetch_top_concepts", lambda n=5: [])
    monkeypatch.setattr(hotboard, "fetch_hot_themes_from_dragon",
                        lambda n=50: [("换手率", 3), ("ST", 1)])
    assert hotboard.summarize_for_agent() == "市场热点(龙虎榜归因): 换手率×3 ST×1"

    monkeypatch.setattr(hotboard, "fetch_hot_themes_from_dragon", lambda n=50: [])
    assert hotboard.summarize_for_agent() == ""


# ════════════════════════════════════════════════════════════════
# northbound.py
# ════════════════════════════════════════════════════════════════


@pytest.fixture
def nb(monkeypatch, tmp_path):
    db = tmp_path / "nb_cache.db"
    monkeypatch.setattr(northbound, "CACHE_DB", str(db))
    return db


def test_northbound_cache_roundtrip(nb):
    assert northbound._cache_get("k") is None
    northbound._cache_set("k", "v")
    assert northbound._cache_get("k") == "v"
    # 过期
    conn = sqlite3.connect(nb)
    conn.execute("UPDATE kv SET ts = ? WHERE k = ?", (0, "k"))
    conn.commit()
    conn.close()
    assert northbound._cache_get("k", ttl=10) is None
    # 写入损坏路径不抛异常
    northbound._cache_set("bad", "x")


def test_northbound_cache_handles_corrupt_db(monkeypatch, tmp_path):
    broken = tmp_path / "notadb"
    broken.write_text("not a sqlite db", encoding="utf-8")
    monkeypatch.setattr(northbound, "CACHE_DB", str(broken))
    assert northbound._cache_get("k") is None
    northbound._cache_set("k", "v")  # 不抛异常


def test_northbound_f_helper():
    assert northbound._f("-") == 0.0
    assert northbound._f("") == 0.0
    assert northbound._f(None) == 0.0
    assert northbound._f("abc") == 0.0
    assert northbound._f("2.5") == 2.5


def test_northbound_flow_summary():
    pos = northbound.NorthboundFlow("2026-01-10", 12.5, 25.0, 37.5)
    assert pos.summary == "🔴 北向资金+37.50亿 (沪+12.50 深+25.00) @ 2026-01-10"
    neg = northbound.NorthboundFlow("2026-01-10", -10.0, -5.0, -15.0)
    assert neg.summary == "🟢 北向资金-15.00亿 (沪-10.00 深-5.00) @ 2026-01-10"


def test_northbound_recent_days_aggregates_and_caches(nb, monkeypatch):
    calls = []
    rows = [
        {"TRADE_DATE": "2026-01-10 00:00:00", "MUTUAL_TYPE": "001", "NET_DEAL_AMT": "10000"},
        {"TRADE_DATE": "2026-01-10 00:00:00", "MUTUAL_TYPE": "002", "NET_DEAL_AMT": "20000"},
        {"TRADE_DATE": "2026-01-10 00:00:00", "MUTUAL_TYPE": "003", "NET_DEAL_AMT": "99999"},
        {"TRADE_DATE": "2026-01-09 00:00:00", "MUTUAL_TYPE": "001", "NET_DEAL_AMT": "-5000"},
        {"TRADE_DATE": "2026-01-09 00:00:00", "MUTUAL_TYPE": "002", "NET_DEAL_AMT": "-"},
        {"TRADE_DATE": "2026-01-08 00:00:00", "MUTUAL_TYPE": "004", "NET_DEAL_AMT": "5000"},
        {"TRADE_DATE": "", "MUTUAL_TYPE": "001", "NET_DEAL_AMT": "100"},
    ]

    def fake(report, **kw):
        calls.append((report, kw))
        return rows

    monkeypatch.setattr(northbound, "em_table", fake)
    out = northbound.fetch_northbound_recent_days(5)
    assert len(calls) == 1
    assert calls[0][0] == "RPT_MUTUAL_DEAL_HISTORY"
    assert calls[0][1]["page_size"] == 20
    assert [f.trade_date for f in out] == ["2026-01-09", "2026-01-10"]  # 升序
    assert out[0].sh_net == pytest.approx(-0.5)
    assert out[0].sz_net == pytest.approx(0.0)
    assert out[0].total_net == pytest.approx(-0.5)
    assert out[1].sh_net == pytest.approx(1.0)
    assert out[1].sz_net == pytest.approx(2.0)
    assert out[1].total_net == pytest.approx(3.0)

    # 第二次命中缓存，不再请求 em_table
    out2 = northbound.fetch_northbound_recent_days(5)
    assert len(calls) == 1
    assert [f.to_dict() if hasattr(f, "to_dict") else f.__dict__ for f in out2] == \
           [f.__dict__ for f in out]


def test_northbound_recent_days_corrupt_cache_fallback(nb, monkeypatch):
    northbound._cache_set("nb_recent_2", "not-json")
    monkeypatch.setattr(northbound, "em_table", lambda report, **kw: [])
    assert northbound.fetch_northbound_recent_days(2) == []


def test_northbound_recent_days_limit_and_today(nb, monkeypatch):
    rows = [
        {"TRADE_DATE": f"2026-01-{d:02d} 00:00:00", "MUTUAL_TYPE": "001", "NET_DEAL_AMT": str(d * 10000)}
        for d in range(1, 8)
    ]
    monkeypatch.setattr(northbound, "em_table", lambda report, **kw: rows)
    out = northbound.fetch_northbound_recent_days(3)
    assert [f.trade_date for f in out] == ["2026-01-05", "2026-01-06", "2026-01-07"]
    today = northbound.fetch_northbound_today()
    assert today is not None and today.trade_date == "2026-01-07"

    monkeypatch.setattr(northbound, "em_table", lambda report, **kw: [])
    monkeypatch.setattr(northbound, "fetch_northbound_recent_days", lambda days=1: [])
    assert northbound.fetch_northbound_today() is None


def test_fetch_stock_northbound(nb, monkeypatch):
    monkeypatch.setattr(northbound, "em_table", lambda report, **kw: [])
    assert northbound.fetch_stock_northbound("600519") is None

    captured = {}

    def fake(report, **kw):
        captured["report"] = report
        captured["kw"] = kw
        return [{
            "SECURITY_NAME": "贵州茅台",
            "TRADE_DATE": "2025-12-31 00:00:00",
            "HOLD_SHARES": "80000000",
            "HOLD_MARKET_CAP": "120000000000",
            "FREE_SHARES_RATIO": "8.5",
            "HOLD_MARKETCAP_CHG1": "12000",
            "HOLD_MARKETCAP_CHG5": "-5000",
        }]

    monkeypatch.setattr(northbound, "em_table", fake)
    s = northbound.fetch_stock_northbound("600519")
    assert s.code == "600519" and s.name == "贵州茅台"
    assert s.trade_date == "2025-12-31"
    assert s.holding_shares == 80_000_000
    assert s.holding_pct == pytest.approx(8.5)
    assert s.cap_change_1d == 12000 and s.cap_change_5d == -5000
    assert captured["report"] == "RPT_MUTUAL_HOLDSTOCKNORTH_STA"
    assert captured["kw"]["page_size"] == 1
    assert 'SECURITY_CODE="600519"' in captured["kw"]["filters"]

    assert s.summary == "北向持股 贵州茅台(600519) 市值1200.00亿 占8.50% | 1日+1.20亿 5日-0.50亿 @ 2025-12-31"
    s2 = northbound.StockNorthboundChange(code="1", name="N", trade_date="d",
                                          holding_market_cap=1e8, holding_pct=1.0,
                                          cap_change_1d=-1e4, cap_change_5d=-2e4)
    assert s2.summary == "北向持股 N(1) 市值1.00亿 占1.00% | 1日-1.00亿 5日-2.00亿 @ d"

    # HOLD_SHARES_RATIO 回退
    monkeypatch.setattr(northbound, "em_table", lambda report, **kw: [{
        "SECURITY_NAME": "X", "HOLD_SHARES_RATIO": "4.2",
    }])
    assert northbound.fetch_stock_northbound("600519").holding_pct == pytest.approx(4.2)


def test_summarize_market_and_stock_for_agent(monkeypatch):
    assert northbound.summarize_market_for_agent([]) == ""
    recent = [
        northbound.NorthboundFlow("2026-01-09", 3.0, 3.0, 6.0),
        northbound.NorthboundFlow("2026-01-10", 4.0, 4.0, 8.0),
    ]
    out = northbound.summarize_market_for_agent(recent)
    assert "近2日均值 +7.00亿/持续流入" in out
    assert "北向资金+8.00亿" in out
    out_outflow = northbound.summarize_market_for_agent(
        [northbound.NorthboundFlow("2026-01-10", -6.0, -6.0, -12.0)]
    )
    assert "持续流出" in out_outflow
    out_flat = northbound.summarize_market_for_agent(
        [northbound.NorthboundFlow("2026-01-10", 1.0, -1.0, 0.0)]
    )
    assert "震荡" in out_flat

    monkeypatch.setattr(northbound, "fetch_northbound_recent_days", lambda days=5: recent)
    assert "北向资金" in northbound.summarize_market_for_agent()

    monkeypatch.setattr(northbound, "fetch_stock_northbound", lambda code: None)
    assert northbound.summarize_stock_for_agent("600519") == ""
    snap = northbound.StockNorthboundChange(code="600519", name="贵州茅台", trade_date="d",
                                            holding_market_cap=1e10, holding_pct=5.0,
                                            cap_change_1d=1e4, cap_change_5d=2e4)
    monkeypatch.setattr(northbound, "fetch_stock_northbound", lambda code: snap)
    assert northbound.summarize_stock_for_agent("600519") == snap.summary
