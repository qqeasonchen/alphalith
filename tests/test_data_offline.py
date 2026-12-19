"""data.py 离线解析测试：腾讯/新浪行情、新闻、基本面摘要、K 线。"""
from __future__ import annotations

import json
import sys
import types
from types import SimpleNamespace

import pytest

from alphalith import data
from alphalith.market import Market


class FakeResp:
    def __init__(self, body):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self._body = body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return self._body


def _patch_urlopen(monkeypatch, body, captured=None, encoding="utf-8"):
    def fake(req, timeout=10):
        if captured is not None:
            captured.append(req.full_url)
        return FakeResp(body.encode(encoding) if isinstance(body, str) else body)
    monkeypatch.setattr("urllib.request.urlopen", fake)


# ── 腾讯 qt 解析 ──
def test_qt_parts(monkeypatch):
    body = 'v_sh600519="1~贵州茅台~600519~1587.00~1580.00";'
    _patch_urlopen(monkeypatch, body, encoding="gbk")
    parts = data._qt_parts("https://qt.gtimg.cn/q=sh600519", marker="v_sh600519")
    assert parts == ["1", "贵州茅台", "600519", "1587.00", "1580.00"]

    # marker 不存在
    assert data._qt_parts("https://x", marker="v_missing") == []

    # 网络异常
    monkeypatch.setattr("urllib.request.urlopen",
                        lambda req, timeout=10: (_ for _ in ()).throw(OSError()))
    assert data._qt_parts("https://x", marker="v_sh600519") == []


# ── 新浪 A 股行情 ──
def test_sina_a_quote(monkeypatch):
    body = ('var hq_str_sh600519="贵州茅台,1580.00,1583.00,1590.00,1600.00,'
            '1570.00,1589.90,1590.10,123456,99999999";')
    urls = []
    _patch_urlopen(monkeypatch, body, urls, encoding="gbk")
    q = data._sina_a("600519.SS")
    assert q is not None
    assert q.symbol == "600519.SS" and q.market == Market.A_STOCK
    assert q.name == "贵州茅台"
    assert q.price == 1590.0 and q.prev_close == 1583.0
    assert q.change_pct == pytest.approx((1590.0 - 1583.0) / 1583.0 * 100)
    assert q.volume == 123456.0
    assert q.source == "sina"
    assert "sh600519" in urls[0]

    data._sina_a("000001.SZ")
    assert "sz000001" in urls[-1]
    data._sina_a("000001")
    assert "sz000001" in urls[-1]
    data._sina_a("600000")
    assert "sh600000" in urls[-1]


def test_sina_a_edge_cases(monkeypatch):
    # 价格为 0 → None
    _patch_urlopen(monkeypatch,
                   'var hq_str_sh600519="X,1,2,0.00,1,1,1,1,1,1";', encoding="gbk")
    assert data._sina_a("600519.SS") is None

    # 字段不足 → None
    _patch_urlopen(monkeypatch, 'var hq_str_sh600519="X,1,2";', encoding="gbk")
    assert data._sina_a("600519.SS") is None

    # 无引号
    _patch_urlopen(monkeypatch, "garbage", encoding="gbk")
    assert data._sina_a("600519.SS") is None

    # 异常
    monkeypatch.setattr("urllib.request.urlopen",
                        lambda req, timeout=10: (_ for _ in ()).throw(OSError()))
    assert data._sina_a("600519.SS") is None


# ── 新浪港股 ──
def test_sina_hk(monkeypatch):
    body = ('var hq_str_rt_hk00700="TENCENT,腾讯控股,380.0,378.0,385.0,375.0,'
            '382.5,4.5,1.19,1000,0,0,555555";')
    urls = []
    _patch_urlopen(monkeypatch, body, urls, encoding="gbk")
    q = data._sina_hk("0700.HK")
    assert q is not None
    assert q.market == Market.HK_STOCK
    assert q.symbol == "0700.HK"
    assert q.name == "腾讯控股"
    assert q.price == 382.5 and q.prev_close == 378.0
    assert q.change_pct == 1.19 and q.volume == 555555.0
    assert q.source == "sina"
    assert "rt_hk00700" in urls[0]

    # 字段不足 → None；无涨跌幅时 0
    _patch_urlopen(monkeypatch, 'var hq_str="a,b";', encoding="gbk")
    assert data._sina_hk("0700.HK") is None
    body2 = 'var hq_str="X,腾讯,1,2,3,4,5,6,,7,8";'
    _patch_urlopen(monkeypatch, body2, encoding="gbk")
    q2 = data._sina_hk("0700.HK")
    assert q2 is not None and q2.change_pct == 0.0 and q2.volume == 0.0


# ── 新浪美股 ──
def test_sina_us(monkeypatch):
    parts = ["NVIDIA Corp", "145.20", "2.50"] + ["0"] * 7 + ["123456"] + ["0"] * 15 + ["141.66"]
    assert len(parts) == 27
    body = 'var hq_str_gb_nvda="' + ",".join(parts) + '";'
    urls = []
    _patch_urlopen(monkeypatch, body, urls, encoding="gbk")
    q = data._sina_us("NASDAQ:NVDA")
    assert q is not None
    assert q.market == Market.US_STOCK
    assert q.name == "NVIDIA Corp"
    assert q.price == 145.2 and q.change_pct == 2.5
    assert q.prev_close == 141.66 and q.volume == 123456.0
    assert q.source == "sina"
    assert "gb_nvda" in urls[0]

    # 字段不足 → None
    _patch_urlopen(monkeypatch, 'var hq_str_gb_nvda="x,1,2";', encoding="gbk")
    assert data._sina_us("NASDAQ:NVDA") is None

    # 昨收为空时用涨跌幅反推
    p2 = list(parts)
    p2[26] = ""
    _patch_urlopen(monkeypatch, 'var hq="' + ",".join(p2) + '";', encoding="gbk")
    q2 = data._sina_us("NASDAQ:NVDA")
    assert q2 is not None
    assert q2.prev_close == pytest.approx(145.2 / 1.025)

    # 名称缺失 → ticker 大写
    p3 = list(parts)
    p3[0] = ""
    _patch_urlopen(monkeypatch, 'var hq="' + ",".join(p3) + '";', encoding="gbk")
    assert data._sina_us("NASDAQ:NVDA").name == "NVDA"


# ── yfinance 美股（假模块） ──
def test_yfinance_us_with_fake_module(monkeypatch):
    class Row(dict):
        def __getitem__(self, k):
            return dict.__getitem__(self, k)

        def get(self, k, default=None):
            return dict.get(self, k, default)

    class ILoc:
        def __init__(self, rows):
            self.rows = rows

        def __getitem__(self, i):
            return self.rows[i]

    class Hist:
        def __init__(self, rows):
            self.rows = rows
            self.empty = not rows

        def __len__(self):
            return len(self.rows)

        @property
        def iloc(self):
            return ILoc(self.rows)

    fake = types.ModuleType("yfinance")
    state = {"rows": [Row(Close=100.0, Volume=1000), Row(Close=110.0, Volume=2000)]}

    class Ticker:
        def __init__(self, t):
            self.t = t

        def history(self, period="2d"):
            return Hist(state["rows"])

    fake.Ticker = Ticker
    monkeypatch.setitem(sys.modules, "yfinance", fake)

    q = data._yfinance_us("NASDAQ:NVDA")
    assert q is not None
    assert q.market == Market.US_STOCK
    assert q.price == 110.0 and q.prev_close == 100.0
    assert q.change_pct == pytest.approx(10.0)
    assert q.volume == 2000.0
    assert q.name == "NVDA" and q.source == "yfinance"

    # 只有一天数据 → prev=last
    state["rows"] = [Row(Close=105.0, Volume=10)]
    q2 = data._yfinance_us("NASDAQ:NVDA")
    assert q2.price == 105.0 and q2.prev_close == 105.0 and q2.change_pct == 0.0

    # 空数据 → None
    state["rows"] = []
    assert data._yfinance_us("NASDAQ:NVDA") is None


# ── fallback 与摘要 ──
@pytest.mark.parametrize("market,base", [
    (Market.A_STOCK, 1587.0),
    (Market.HK_STOCK, 385.0),
    (Market.US_STOCK, 145.0),
])
def test_fallback_quote(market, base):
    q = data._fallback_quote("X", market)
    assert q.price == base
    assert q.prev_close == base * 0.985
    assert q.change_pct == 1.5
    assert q.source == "fallback"
    assert q.name == "X"


def test_make_history_summary():
    fb = data._fallback_quote("X", Market.A_STOCK)
    assert "占位数据" in data._make_history_summary(fb)

    up = data.Quote(symbol="A", market=Market.A_STOCK, price=110.0, prev_close=100.0,
                    change_pct=10.0, volume=5000, name="甲公司", source="sina")
    s = data._make_history_summary(up)
    assert "甲公司(A)" in s and "实时价 110.00" in s and "上行 +10.00%" in s

    down = data.Quote(symbol="B", market=Market.A_STOCK, price=90.0, prev_close=100.0,
                      change_pct=-10.0, volume=5000, name="乙公司", source="sina")
    assert "下行 -10.00%" in data._make_history_summary(down)

    flat = data.Quote(symbol="C", market=Market.A_STOCK, price=100.0, prev_close=100.0,
                      change_pct=0.0, volume=0, name="丙公司", source="sina")
    assert "持平 +0.00%" in data._make_history_summary(flat)


def test_fetch_quote_routing(monkeypatch):
    qa = data.Quote("A", Market.A_STOCK, 1, 1, 0, 1, "a", "akshare")
    qh = data.Quote("H", Market.HK_STOCK, 1, 1, 0, 1, "h", "akshare")
    qu = data.Quote("U", Market.US_STOCK, 1, 1, 0, 1, "u", "yfinance")

    # A：akshare 命中
    monkeypatch.setattr(data, "_akshare_a", lambda s: qa)
    monkeypatch.setattr(data, "_sina_a", lambda s: pytest.fail("不应走新浪"))
    assert data._fetch_quote("600519.SS", Market.A_STOCK) is qa

    # A：akshare 失败 → 新浪
    monkeypatch.setattr(data, "_akshare_a", lambda s: None)
    monkeypatch.setattr(data, "_sina_a", lambda s: qa)
    assert data._fetch_quote("600519.SS", Market.A_STOCK) is qa

    # 港股
    monkeypatch.setattr(data, "_akshare_hk", lambda s: qh)
    assert data._fetch_quote("0700.HK", Market.HK_STOCK) is qh
    monkeypatch.setattr(data, "_akshare_hk", lambda s: None)
    monkeypatch.setattr(data, "_sina_hk", lambda s: qh)
    assert data._fetch_quote("0700.HK", Market.HK_STOCK) is qh

    # 美股
    monkeypatch.setattr(data, "_yfinance_us", lambda s: qu)
    assert data._fetch_quote("NASDAQ:NVDA", Market.US_STOCK) is qu
    monkeypatch.setattr(data, "_yfinance_us", lambda s: None)
    monkeypatch.setattr(data, "_sina_us", lambda s: qu)
    assert data._fetch_quote("NASDAQ:NVDA", Market.US_STOCK) is qu

    # 全部失败 → fallback
    monkeypatch.setattr(data, "_sina_us", lambda s: None)
    q = data._fetch_quote("NASDAQ:NVDA", Market.US_STOCK)
    assert q.source == "fallback" and q.price == 145.0


# ── 东财新闻 ──
def test_eastmoney_news(monkeypatch):
    payload = {"result": {"cmsArticleWebOld": [
        {"title": "<em>贵州茅台</em> 年度业绩预增公告"},
        {"title": ""},
        {"title": "白酒板块集体走强"},
    ]}}
    body = "cb(" + json.dumps(payload, ensure_ascii=False) + ");"
    _patch_urlopen(monkeypatch, body)
    news = data._eastmoney_news("600519", Market.A_STOCK)
    assert news == ["贵州茅台 年度业绩预增公告", "白酒板块集体走强"]

    # 非 JSONP 文本 → []
    _patch_urlopen(monkeypatch, "plain text")
    assert data._eastmoney_news("600519", Market.A_STOCK) == []

    # 异常 → []
    monkeypatch.setattr("urllib.request.urlopen",
                        lambda req, timeout=10: (_ for _ in ()).throw(OSError()))
    assert data._eastmoney_news("NVDA", Market.US_STOCK) == []


# ── 基本面摘要函数 ──
def _parts(n=60, **kv):
    p = [""] * n
    for k, v in kv.items():
        p[int(k[1:])] = v
    return p


def test_sina_a_fundamental(monkeypatch):
    p = _parts(60, p1="贵州茅台", p52="22.5", p46="8.1", p39="30.0", p45="20000", p44="18000")
    monkeypatch.setattr(data, "_qt_parts", lambda url, marker: p)
    s = data._sina_a_fundamental("600519")
    assert s.startswith("贵州茅台(600519) 基本面")
    assert "PE(TTM) 22.5" in s and "PB 8.1" in s and "ROE 30.0%" in s
    assert "总市值 ¥20000亿" in s and "流通市值 ¥18000亿" in s

    # 短数据 → ""
    monkeypatch.setattr(data, "_qt_parts", lambda url, marker: ["x"] * 10)
    assert data._sina_a_fundamental("600519") == ""

    # 各项为零 → 只有标题（视为无基本面）
    p_zero = _parts(60, p1="贵州茅台", p52="0.00", p46="0.00", p39="0.00")
    monkeypatch.setattr(data, "_qt_parts", lambda url, marker: p_zero)
    assert data._sina_a_fundamental("600519") == ""


def test_eastmoney_hk_fundamental(monkeypatch):
    calls = []

    def fake_qt(url, marker):
        calls.append(marker)
        if len(calls) == 1:
            return ["x"] * 10  # 第一次不足 50 → 回退
        return _parts(50, p1="腾讯控股", p39="18.5", p44="35000")

    monkeypatch.setattr(data, "_qt_parts", fake_qt)
    s = data._eastmoney_hk_fundamental("0700")
    assert len(calls) == 2
    assert s.startswith("腾讯控股(0700) 基本面")
    assert "PE 18.5" in s and "总市值 HK$35000亿" in s

    # 非数字值被忽略
    monkeypatch.setattr(data, "_qt_parts",
                        lambda url, marker: _parts(50, p1="腾讯", p39="--", p44="abc"))
    assert data._eastmoney_hk_fundamental("0700") == ""

    monkeypatch.setattr(data, "_qt_parts", lambda url, marker: ["x"] * 10)
    assert data._eastmoney_hk_fundamental("0700") == ""


def test_eastmoney_us_fundamental(monkeypatch):
    calls = []

    def fake_qt(url, marker):
        calls.append(marker)
        return _parts(50, p1="NVIDIA Corp", p39="35.2", p45="25000")

    monkeypatch.setattr(data, "_qt_parts", fake_qt)
    s = data._eastmoney_us_fundamental("NVDA")
    assert calls == ["v_usNVDA.OQ"]
    assert s.startswith("NVIDIA Corp(NVDA) 基本面")
    assert "PE 35.2" in s and "总市值 $25000亿" in s

    # 第一个代码失败 → 换 .N / 无后缀
    tries = []

    def fake_qt2(url, marker):
        tries.append(marker)
        if len(tries) < 3:
            return []
        return _parts(50, p1="Apple", p39="20", p45="30000")

    monkeypatch.setattr(data, "_qt_parts", fake_qt2)
    s2 = data._eastmoney_us_fundamental("AAPL")
    assert tries == ["v_usAAPL.OQ", "v_usAAPL.N", "v_usAAPL"]
    assert "Apple(AAPL)" in s2

    monkeypatch.setattr(data, "_qt_parts", lambda url, marker: [])
    assert data._eastmoney_us_fundamental("AAPL") == ""


# ── K 线 ──
def test_qt_kline_code():
    assert data._qt_kline_code("600519.SS", Market.A_STOCK) == "sh600519"
    assert data._qt_kline_code("000001.SZ", Market.A_STOCK) == "sz000001"
    assert data._qt_kline_code("0700.HK", Market.HK_STOCK) == "hk00700"
    assert data._qt_kline_code("NASDAQ:NVDA", Market.US_STOCK) == "usNVDA.OQ"


def test_load_history(monkeypatch):
    payload = {"data": {"sh600519": {"qfqday": [
        ["2026-01-02", "1700.00", "1710.00", "1720.00", "1690.00", "1000"],
        ["2026-01-03", "bad", "bad", "bad", "bad", "bad"],
        ["short"],
    ]}}}
    urls = []
    _patch_urlopen(monkeypatch, json.dumps(payload), urls)
    bars = data.load_history("600519", days=30)
    assert len(bars) == 1
    b = bars[0]
    assert b.date == "2026-01-02"
    assert b.open == 1700.0 and b.close == 1710.0
    assert b.high == 1720.0 and b.low == 1690.0
    assert b.volume == 1000.0
    assert "sh600519,day,,,30,qfq" in urls[0]

    # 无 qfqday 时回退 day
    payload2 = {"data": {"sh600519": {"day": [
        ["2026-01-02", "1", "2", "3", "4", "5"],
    ]}}}
    _patch_urlopen(monkeypatch, json.dumps(payload2))
    assert len(data.load_history("600519")) == 1

    # 异常 / 缺数据 → []
    monkeypatch.setattr("urllib.request.urlopen",
                        lambda req, timeout=10: (_ for _ in ()).throw(OSError()))
    assert data.load_history("600519") == []
    _patch_urlopen(monkeypatch, json.dumps({"data": {}}))
    assert data.load_history("600519") == []


# ── 离线 load_market_data ──
def test_load_market_data_offline(offline):
    md = data.load_market_data("600519")
    assert md.quote.source == "fallback"
    assert md.quote.price == 1587.0
    assert md.quote.symbol == "600519.SS"
    assert any("降级" in h for h in md.news_headlines)
    assert "占位" in md.sentiment_note
    assert "占位" in md.fundamental_note
    assert "占位数据" in md.history_summary
    assert md.sources == {"quote": "fallback", "news": "fallback"}
    assert md.signal_score is None

    md_hk = data.load_market_data("0700.HK")
    assert md_hk.quote.market == Market.HK_STOCK and md_hk.quote.price == 385.0
    md_us = data.load_market_data("NVDA")
    assert md_us.quote.market == Market.US_STOCK and md_us.quote.price == 145.0
